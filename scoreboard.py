"""TAB 记分板全量识别（只读画面，VA-HUD 唯一识别方式）。

闲置电脑以观战席进入对局、由人/物理方式按住 TAB 显示记分板，
本模块只截取画面做 OCR / 模板匹配：不读内存、不调用游戏接口、不自动按键。

识别内容（10 行选手）：ID、英雄（模板匹配，无模板回退手动）、资金、
KDA、大招点数、存活状态（行亮度启发式）。
容错：ID 模糊匹配预录入名单、数字合理性校验、连续帧确认、
识别失败保留上次值并标记置信度（见 ScoreboardTracker）。
"""
import difflib
import os
import re

import cv2
import numpy as np

from digits import DigitRecognizer, preprocess, segment_digits, _find_font, _normalize_digit
from paths import app_dir, resource_dir

# 数字合理范围：资金 0-9000，K/D/A 0-60，大招点数 0-9
RANGES = {"credits": (0, 9000), "kills": (0, 60), "deaths": (0, 60),
          "assists": (0, 60), "ult_points": (0, 9)}


def fuzzy_match_id(text, roster_ids, threshold=0.55):
    """把 OCR/模板读出的 ID 模糊匹配到预录入名单。返回 (id, 相似度) 或 (None, 最佳相似度)。"""
    if not text:
        return None, 0.0
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", text).upper()
    if not cleaned:
        return None, 0.0
    best_id, best_ratio = None, 0.0
    for rid in roster_ids:
        ratio = difflib.SequenceMatcher(None, cleaned, rid.upper()).ratio()
        if ratio > best_ratio:
            best_id, best_ratio = rid, ratio
    if best_ratio >= threshold:
        return best_id, best_ratio
    return None, best_ratio


def cell_binary(image):
    """真实记分板单元格 -> 白字黑底二值图。

    记分板是半透明面板（青/红底，背景场景会透出来），文字是白色或
    高亮行的黄色。用 HSV 取「高亮度且低饱和（白字）或黄色」像素，
    比 Otsu 全局阈值更能压掉透出的背景；再裁掉上下边框线区域并放大。
    """
    if image is None or image.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)
    h = image.shape[0]
    img = image[int(h * 0.08):max(int(h * 0.92), int(h * 0.08) + 1)]
    if img.ndim == 3:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        white = cv2.inRange(hsv, np.array([0, 0, 165]), np.array([180, 95, 255]))
        yellow = cv2.inRange(hsv, np.array([18, 90, 165]), np.array([38, 255, 255]))
        binary = white | yellow
    else:
        _, binary = cv2.threshold(img, 165, 255, cv2.THRESH_BINARY)
    binary = cv2.resize(binary, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    return cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)


def valid_number(field, value):
    if value is None:
        return False
    lo, hi = RANGES[field]
    return lo <= value <= hi


class CharRecognizer:
    """无 Tesseract 时的 ID 识别兜底：渲染 A-Z/0-9 模板逐字匹配。

    只适合大写字母+数字的 ID；真实 ID 含大小写/符号时请装 Tesseract
    并在 config 开启 use_tesseract_ocr，读出后再模糊匹配名单。
    """

    CHARSET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"

    def __init__(self, config=None):
        config = config or {}
        self.digit_rec = DigitRecognizer(config)
        self.templates = {}
        font = _find_font(config.get("template_font_path", ""))
        if font:
            from PIL import Image, ImageDraw, ImageFont
            f = ImageFont.truetype(font, 64)
            for ch in self.CHARSET:
                img = Image.new("L", (80, 96), 0)
                ImageDraw.Draw(img).text((40, 48), ch, fill=255, font=f, anchor="mm")
                _, binary = cv2.threshold(np.array(img), 80, 255, cv2.THRESH_BINARY)
                norm = _normalize_digit(binary)
                if norm is not None:
                    self.templates[ch] = norm

    def _match_char(self, norm):
        best, best_score = None, -1.0
        a = norm > 127
        if not a.any():
            return None, 0.0
        dist_to_a = cv2.distanceTransform((~a).astype(np.uint8), cv2.DIST_L2, 3)
        for ch, tpl in self.templates.items():
            b = tpl > 127
            inter = np.count_nonzero(a & b)
            union = np.count_nonzero(a | b)
            iou = inter / union if union else 0.0
            dist_to_b = cv2.distanceTransform((~b).astype(np.uint8), cv2.DIST_L2, 3)
            chamfer = (dist_to_b[a].mean() + dist_to_a[b].mean()) / 2.0
            score = iou * 0.4 + (1.0 / (1.0 + chamfer)) * 0.6
            if score > best_score:
                best, best_score = ch, float(score)
        return best, best_score

    def recognize_text(self, image):
        """模板匹配读一行大写字母/数字文本，返回 (text, 平均置信度)。"""
        if image is None or image.size == 0 or not self.templates:
            return "", 0.0
        binary = cell_binary(image)
        glyphs = segment_digits(binary)
        chars, scores = [], []
        for norm in glyphs:
            ch, score = self._match_char(norm)
            if ch is None or score < 0.28:
                continue
            chars.append(ch)
            scores.append(score)
        if not chars:
            return "", 0.0
        return "".join(chars), float(np.mean(scores))

    def recognize_number(self, image, field):
        """模板匹配读数字并做合理性校验，返回 (value|None, 置信度)。"""
        if image is None or image.size == 0:
            return None, 0.0
        binary = cell_binary(image)
        glyphs = segment_digits(binary)
        if not glyphs or len(glyphs) > 5:
            return None, 0.0
        chars, scores = [], []
        for norm in glyphs:
            digit, score = self.digit_rec.match_digit(norm)
            if digit is None or score < 0.35:
                return None, 0.0
            chars.append(str(digit))
            scores.append(score)
        value = int("".join(chars))
        if not valid_number(field, value):
            return None, 0.0
        return value, float(np.mean(scores))

    def recognize_ult(self, image):
        """大招列真实格式是「当前 / 上限」或 READY。

        返回 (points|None, max|None, ready, 置信度)。READY 时点数未知
        （上限因英雄而异），只标记 ready，不编造点数。
        """
        if image is None or image.size == 0:
            return None, None, False, 0.0
        glyphs = segment_digits(cell_binary(image))
        if len(glyphs) >= 4:  # READY 五个字母；x/y 只有 3 个字形
            return None, None, True, 0.7
        if len(glyphs) == 1:  # 合成测试/旧格式单数字
            digit, score = self.digit_rec.match_digit(glyphs[0])
            if digit is not None and score >= 0.35:
                return digit, None, False, score
            return None, None, False, 0.0
        if len(glyphs) in (2, 3):  # 当前 / 上限；高分辨率下斜杠可能被过滤成 2 字形
            cur, s1 = self.digit_rec.match_digit(glyphs[0])
            top, s2 = self.digit_rec.match_digit(glyphs[-1])
            if cur is not None and s1 >= 0.35:
                return cur, top if s2 >= 0.35 else None, False, float((s1 + s2) / 2)
        return None, None, False, 0.0


class ScoreboardRecognizer:
    """按 config 区域切分 10 行，逐行识别。输入为整帧 BGR 图（1920x1080 基准，可缩放）。"""

    def __init__(self, config=None):
        self.config = config or {}
        sb = self.config.get("scoreboard", {})
        self.region = sb.get("region", {"x": 360, "y": 210, "width": 1200,
                                        "row_height": 52, "row_gap": 4, "team_gap": 36})
        self.columns = sb.get("columns", {})
        self.fuzzy_threshold = float(sb.get("id_fuzzy_threshold", 0.55))
        self.agent_threshold = float(sb.get("agent_match_threshold", 0.72))
        self.alive_threshold = float(sb.get("alive_brightness_threshold", 70))
        self.use_ocr = bool(self.config.get("use_tesseract_ocr", False))
        self.tesseract_cmd = self.config.get("tesseract_cmd", "")
        self.chars = CharRecognizer(self.config)
        roster = self.config.get("roster", {})
        self.roster = {"left": roster.get("left", []), "right": roster.get("right", [])}
        self.roster_ids = [p["id"] for p in self.roster["left"] + self.roster["right"]]
        self.agent_templates = self._load_agent_templates(sb.get("agent_template_dir", "templates/agents"))

    def _load_agent_templates(self, rel_dir):
        """templates/agents/<英雄名>.png，文件名即英雄名。无模板返回 {}（回退手动选择）。"""
        # 优先 exe 同目录 templates/（用户自采），没有再用打包资源
        path = os.path.join(app_dir(), rel_dir)
        if not os.path.isdir(path):
            path = os.path.join(resource_dir(), rel_dir)
        templates = {}
        if os.path.isdir(path):
            for name in sorted(os.listdir(path)):
                if name.lower().endswith((".png", ".jpg", ".bmp")):
                    img = cv2.imread(os.path.join(path, name), cv2.IMREAD_GRAYSCALE)
                    if img is not None:
                        templates[os.path.splitext(name)[0]] = img
        return templates

    def row_boxes(self, frame_w, frame_h):
        """返回 10 个行框 (x, y, w, h)，按帧尺寸相对 config 基准缩放。"""
        sx = frame_w / float(self.config.get("screen_width", 1920))
        sy = frame_h / float(self.config.get("screen_height", 1080))
        r = self.region
        boxes = []
        y = r["y"]
        for i in range(10):
            if i == 5:
                y += r.get("team_gap", 0)
            boxes.append((int(r["x"] * sx), int(y * sy),
                          int(r["width"] * sx), int(r["row_height"] * sy)))
            y += r["row_height"] + r.get("row_gap", 0)
        return boxes

    def _column(self, row_img, name):
        start, end = self.columns.get(name, (0, 0))
        w = row_img.shape[1]
        return row_img[:, int(start * w):max(int(end * w), int(start * w) + 1)]

    def _ocr_text(self, image, whitelist=None):
        try:
            import pytesseract
            if self.tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = self.tesseract_cmd
            binary = preprocess(image)
            cfg = "--psm 7"
            if whitelist:
                cfg += f" -c tessedit_char_whitelist={whitelist}"
            return pytesseract.image_to_string(binary, config=cfg).strip()
        except Exception:
            return ""

    def _match_agent(self, cell):
        if not self.agent_templates or cell.size == 0:
            return None, 0.0
        gray = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY) if cell.ndim == 3 else cell
        best, best_score = None, 0.0
        for name, tpl in self.agent_templates.items():
            if tpl.shape[0] > gray.shape[0] or tpl.shape[1] > gray.shape[1]:
                tpl_r = cv2.resize(tpl, (min(tpl.shape[1], gray.shape[1]),
                                          min(tpl.shape[0], gray.shape[0])))
            else:
                tpl_r = tpl
            res = cv2.matchTemplate(gray, tpl_r, cv2.TM_CCOEFF_NORMED)
            score = float(res.max()) if res.size else 0.0
            if score > best_score:
                best, best_score = name, score
        if best_score >= self.agent_threshold:
            return best, best_score
        return None, best_score

    def recognize_frame(self, frame):
        """识别一帧记分板，返回 10 条选手记录（字段可为 None 表示本帧没读到）。"""
        h, w = frame.shape[:2]
        results = []
        for i, (x, y, rw, rh) in enumerate(self.row_boxes(w, h)):
            row = frame[max(y, 0):y + rh, max(x, 0):x + rw]
            team = "left" if i < 5 else "right"
            slot = i % 5
            rec = {"team": team, "slot": slot, "id": None, "id_raw": "",
                   "agent": None, "credits": None, "kills": None, "deaths": None,
                   "assists": None, "ult_points": None, "ult_max": None,
                   "ult_ready": None, "alive": None,
                   "confidence": 0.0}
            if row.size == 0:
                results.append(rec)
                continue
            confs = []
            # ID：OCR 优先，否则模板字符匹配；再模糊匹配名单
            id_cell = self._column(row, "id")
            if self.use_ocr:
                raw = self._ocr_text(id_cell)
                id_conf = 0.8 if raw else 0.0
            else:
                raw, id_conf = self.chars.recognize_text(id_cell)
            rec["id_raw"] = raw
            matched, ratio = fuzzy_match_id(raw, self.roster_ids, self.fuzzy_threshold)
            if matched:
                rec["id"] = matched
                confs.append(max(id_conf, ratio))
            # 数字列
            for field, col in (("credits", "credits"), ("kills", "kills"),
                               ("deaths", "deaths"), ("assists", "assists")):
                cell = self._column(row, col)
                if self.use_ocr:
                    text = re.sub(r"\D", "", self._ocr_text(cell, "0123456789"))
                    value = int(text) if text else None
                    conf = 0.8 if value is not None else 0.0
                    if not valid_number(field, value):
                        value, conf = None, 0.0
                else:
                    value, conf = self.chars.recognize_number(cell, field)
                rec[field] = value
                if value is not None:
                    confs.append(conf)
            # 大招列：「当前 / 上限」或 READY（OCR 路径同样按此格式解析）
            ult_cell = self._column(row, "ult")
            if self.use_ocr:
                text = self._ocr_text(ult_cell).upper()
                m = re.search(r"(\d)\s*/\s*(\d)", text)
                if "READY" in text:
                    rec["ult_ready"] = True
                    confs.append(0.8)
                elif m:
                    rec["ult_points"], rec["ult_max"] = int(m.group(1)), int(m.group(2))
                    rec["ult_ready"] = False
                    confs.append(0.8)
            else:
                points, top, ready, uconf = self.chars.recognize_ult(ult_cell)
                rec["ult_points"], rec["ult_max"] = points, top
                rec["ult_ready"] = ready if (ready or points is not None) else None
                if points is not None or ready:
                    confs.append(uconf)
            # 英雄模板匹配（无模板 -> None，上层回退手动/名单默认）
            agent, agent_conf = self._match_agent(self._column(row, "agent"))
            rec["agent"] = agent
            if agent:
                confs.append(agent_conf)
            # 存活：行内文字亮度启发式——取亮度 98 分位（文字像素），
            # 死亡行文字通常变灰变暗。阈值需按实机画面校准。
            gray = cv2.cvtColor(row, cv2.COLOR_BGR2GRAY) if row.ndim == 3 else row
            rec["alive"] = bool(np.percentile(gray, 98) >= self.alive_threshold)
            rec["confidence"] = round(float(np.mean(confs)), 3) if confs else 0.0
            results.append(rec)
        return results


class ScoreboardTracker:
    """连续帧确认 + 保留上次值：同一选手同一字段连续 confirm_frames 帧一致才更新。"""

    FIELDS = ("id", "agent", "credits", "kills", "deaths", "assists", "ult_points", "ult_max", "ult_ready", "alive")

    def __init__(self, config=None):
        sb = (config or {}).get("scoreboard", {})
        self.confirm_frames = int(sb.get("confirm_frames", 2))
        self.current = [dict(team="left" if i < 5 else "right", slot=i % 5,
                             **{f: None for f in self.FIELDS}, confidence=0.0)
                        for i in range(10)]
        self._pending = [dict() for _ in range(10)]  # field -> (value, count)

    def feed(self, records):
        """喂入一帧 recognize_frame 结果，返回当前确认后的 10 条记录。"""
        for i, rec in enumerate(records[:10]):
            cur = self.current[i]
            for field in self.FIELDS:
                value = rec.get(field)
                if value is None:
                    continue  # 识别失败保留上次值
                if value == cur[field]:
                    self._pending[i].pop(field, None)
                    continue
                # KDA/资金等数字下降多半误读（资金可因买枪下降，KDA 不应下降）
                if field in ("kills", "deaths", "assists") and cur[field] is not None \
                        and value < cur[field]:
                    continue
                prev_value, count = self._pending[i].get(field, (None, 0))
                count = count + 1 if prev_value == value else 1
                if count >= self.confirm_frames:
                    cur[field] = value
                    self._pending[i].pop(field, None)
                else:
                    self._pending[i][field] = (value, count)
            if rec.get("confidence"):
                cur["confidence"] = rec["confidence"]
        return [dict(r) for r in self.current]
