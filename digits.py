"""数字/字符模板匹配基础模块（供 TAB 记分板识别使用）。

OpenCV 预处理 + 连通域分割 + 字体模板匹配。只处理传入的图像数组，
不截屏、不碰游戏进程。原方案A顶部比分条已移除，本模块只保留
记分板读 ID/资金/KDA/大招所需的数字与字符匹配能力。
"""
import os

import cv2
import numpy as np

from paths import app_dir

TEMPLATE_DIR = os.path.join(app_dir(), "templates")

# 模板字体候选：Windows 优先 Arial Bold，Linux 用 DejaVu / Liberation / Noto
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]

# 归一化后的单个数字模板尺寸
DIGIT_W, DIGIT_H = 40, 56


def _find_font(configured=""):
    if configured and os.path.isfile(configured):
        return configured
    for p in _FONT_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def _normalize_digit(binary):
    """把二值图（白字黑底）裁到内容边框，等比缩放后居中放入固定尺寸画布。

    保宽高比很重要：直接拉伸会让 3 和 8、1 和 7 变得难以区分。
    """
    ys, xs = np.where(binary > 0)
    if len(xs) == 0:
        return None
    crop = binary[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = crop.shape
    scale = min(DIGIT_W / w, DIGIT_H / h)
    resized = cv2.resize(crop, (max(1, round(w * scale)), max(1, round(h * scale))),
                         interpolation=cv2.INTER_AREA)
    canvas = np.zeros((DIGIT_H, DIGIT_W), dtype=np.uint8)
    y0 = (DIGIT_H - resized.shape[0]) // 2
    x0 = (DIGIT_W - resized.shape[1]) // 2
    canvas[y0:y0 + resized.shape[0], x0:x0 + resized.shape[1]] = resized
    return canvas


def _render_templates(font_path):
    """用字体渲染 0-9 作为模板。返回 {digit: normalized_binary}。"""
    from PIL import Image, ImageDraw, ImageFont

    templates = {}
    if not font_path:
        return templates
    font = ImageFont.truetype(font_path, 64)
    for d in range(10):
        img = Image.new("L", (80, 96), 0)
        draw = ImageDraw.Draw(img)
        draw.text((40, 48), str(d), fill=255, font=font, anchor="mm")
        arr = np.array(img)
        _, binary = cv2.threshold(arr, 80, 255, cv2.THRESH_BINARY)
        norm = _normalize_digit(binary)
        if norm is not None:
            templates[d] = norm
    return templates


def _load_user_templates():
    """加载 templates/ 下用户校准采集的数字样本，文件名如 0.png、7.png、7_2.png。

    有用户样本时优先使用（真实游戏字体），没有则回退到字体渲染模板。
    """
    templates = {}
    if not os.path.isdir(TEMPLATE_DIR):
        return templates
    for name in sorted(os.listdir(TEMPLATE_DIR)):
        if not name.lower().endswith((".png", ".jpg", ".bmp")):
            continue
        stem = os.path.splitext(name)[0]
        if not stem or not stem[0].isdigit():
            continue
        digit = int(stem[0])
        img = cv2.imread(os.path.join(TEMPLATE_DIR, name), cv2.IMREAD_GRAYSCALE)
        if img is None:
            continue
        binary = preprocess(img)
        norm = _normalize_digit(binary)
        if norm is not None:
            templates.setdefault(digit, []).append(norm)
    return templates


def preprocess(gray):
    """灰度图 -> 白字黑底二值图。自动判断文字明暗（比分通常是浅色字深色底）。"""
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    # 放大 3 倍让小数字的笔画更完整
    up = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    up = cv2.GaussianBlur(up, (3, 3), 0)
    _, binary = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # 文字应占少数像素；若白色占多数说明是黑字白底，翻转
    if np.count_nonzero(binary) > binary.size * 0.5:
        binary = cv2.bitwise_not(binary)
    # 去噪：去掉很小的孤立噪点
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    return binary


def segment_digits(binary):
    """按连通域把二值图切成单个数字（从左到右），返回归一化数字图列表。"""
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h_img = binary.shape[0]
    boxes = []
    for c in contours:
        x, y, w, hh = cv2.boundingRect(c)
        # 过滤太小/太矮的噪点和横贯整图的边框线
        # 真实记分板数字只有约 13px 高（1080p），小写字母更矮，阈值放宽
        if hh < h_img * 0.28 or w < 3 or hh > h_img * 0.98:
            continue
        if cv2.contourArea(c) < 12:
            continue
        boxes.append((x, y, w, hh))
    boxes.sort(key=lambda b: b[0])
    # 合并横向重叠的框（同一数字被切成两半的情况少见，做个兜底）
    merged = []
    for b in boxes:
        if merged and b[0] < merged[-1][0] + merged[-1][2] * 0.5:
            px, py, pw, ph = merged[-1]
            nx, ny = min(px, b[0]), min(py, b[1])
            merged[-1] = (nx, ny, max(px + pw, b[0] + b[2]) - nx,
                          max(py + ph, b[1] + b[3]) - ny)
        else:
            merged.append(b)
    digits = []
    for x, y, w, hh in merged:
        norm = _normalize_digit(binary[y:y + hh, x:x + w])
        if norm is not None:
            digits.append(norm)
    return digits


class DigitRecognizer:
    def __init__(self, config=None):
        config = config or {}
        font = _find_font(config.get("template_font_path", ""))
        rendered = _render_templates(font)
        self.templates = {d: [t] for d, t in rendered.items()}
        # 真实游戏字体偏窄（DIN 类），多渲染几款常见字体作模板补充，
        # 提高真实截图数字匹配率；不存在的字体自动跳过
        for extra in (r"C:\Windows\Fonts\arialn.ttf",
                      r"C:\Windows\Fonts\bahnschrift.ttf",
                      "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                      "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
                      "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
                      "/usr/share/fonts/truetype/noto/NotoSans-CondensedBold.ttf",
                      "/usr/share/fonts/truetype/noto/NotoSans-Condensed.ttf"):
            if extra != font and os.path.isfile(extra):
                for d, t in _render_templates(extra).items():
                    self.templates.setdefault(d, []).append(t)
        user = _load_user_templates()
        for d, samples in user.items():
            # 用户真实样本优先，字体模板作补充
            self.templates[d] = samples + self.templates.get(d, [])
        self.font_used = font
        self.user_template_digits = sorted(user.keys())

    def match_digit(self, norm):
        """模板匹配单个数字，返回 (digit, score)。

        score = IoU 与双向倒角距离的组合：IoU 看重叠，倒角距离惩罚
        "多出来的笔画"（如把 3 误读成 8 时左侧多出的竖笔），区分度更好。
        """
        best_digit, best_score = None, -1.0
        a = norm > 127
        if not a.any():
            return None, 0.0
        dist_to_a = cv2.distanceTransform((~a).astype(np.uint8), cv2.DIST_L2, 3)
        for digit, samples in self.templates.items():
            for tpl in samples:
                b = tpl > 127
                if not b.any():
                    continue
                inter = np.count_nonzero(a & b)
                union = np.count_nonzero(a | b)
                iou = inter / union if union else 0.0
                dist_to_b = cv2.distanceTransform((~b).astype(np.uint8), cv2.DIST_L2, 3)
                chamfer = (dist_to_b[a].mean() + dist_to_a[b].mean()) / 2.0
                score = iou * 0.4 + (1.0 / (1.0 + chamfer)) * 0.6
                if score > best_score:
                    best_digit, best_score = digit, float(score)
        return best_digit, best_score
