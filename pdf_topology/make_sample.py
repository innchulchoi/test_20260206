"""게시물 속 도면과 비슷한 질소(N2) 분배 배관 계통도를 벡터 PDF로 만든다.

실제 CAD에서 내보낸 PDF처럼 선(배관), 텍스트(라인 태그), off-page 커넥터(오각형)만으로
구성하고, 평가용 정답(ground_truth.json)을 함께 저장한다.

일부러 넣은 함정:
  1. 벤트 라인이 메인 헤더를 '교차'만 하고 연결되지 않음 (교차 ≠ 분기)
  2. 태그 하나를 이웃 라인 쪽으로 치우쳐 배치 (오배정 유도)
  3. 태그가 빠진 가지 하나 (사람 검토 필요)
  4. 세로 방향(90° 회전) 텍스트, 태그 박스/도곽선 같은 비배관 선

사용법: python make_sample.py [출력폴더]
"""
import json
import sys
from pathlib import Path

from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen import canvas

W, H = landscape(A3)  # 1190.55 x 841.89 pt

BLUE = (0.10, 0.30, 0.85)
GREEN = (0.20, 0.60, 0.20)
GRAY = (0.45, 0.45, 0.45)
UNIT_COLORS = {11: (0.55, 0.20, 0.70), 12: (0.10, 0.55, 0.65), 13: (0.80, 0.40, 0.10), 14: (0.70, 0.15, 0.35)}


class Drawing:
    """y가 아래로 증가하는(PDF 뷰어/PyMuPDF와 같은) 좌표계로 그리기 위한 얇은 래퍼."""

    def __init__(self, path):
        self.c = canvas.Canvas(str(path), pagesize=(W, H))

    def y(self, y):
        return H - y

    def pipe(self, x1, y1, x2, y2, color, width=1.2):
        c = self.c
        c.setStrokeColorRGB(*color)
        c.setLineWidth(width)
        c.line(x1, self.y(y1), x2, self.y(y2))

    def text(self, x, y, s, size=5.0, rot=0, box=False):
        c = self.c
        c.saveState()
        c.setFillColorRGB(0, 0, 0)
        c.setFont("Helvetica", size)
        tw = c.stringWidth(s, "Helvetica", size)
        c.translate(x, self.y(y))
        c.rotate(rot)
        c.drawString(0, 0, s)
        if box:  # 태그 박스: 얇은 사각형 (배관으로 오인되면 안 됨)
            c.setStrokeColorRGB(0.3, 0.3, 0.3)
            c.setLineWidth(0.3)
            c.rect(-1.5, -1.8, tw + 3, size + 2.6, stroke=1, fill=0)
        c.restoreState()
        return tw

    def text_center(self, cx, y, s, size=5.0, box=False):
        tw = self.c.stringWidth(s, "Helvetica", size)
        self.text(cx - tw / 2, y, s, size, box=box)

    def connector(self, ax, ay, direction, lines, length=80, thick=24):
        """off-page 커넥터(오각형). (ax, ay)는 배관이 닿는 점, direction은 뾰족한 쪽 방향."""
        c = self.c
        h = thick / 2
        tip = 8
        if direction in ("left", "right"):
            s = -1 if direction == "left" else 1
            far = ax + s * length
            pts = [(ax, ay - h), (far - s * tip, ay - h), (far, ay), (far - s * tip, ay + h), (ax, ay + h)]
            cx = (ax + far - s * tip) / 2
        else:
            s = -1 if direction == "up" else 1
            far = ay + s * length
            pts = [(ax - h, ay), (ax - h, far - s * tip), (ax, far), (ax + h, far - s * tip), (ax + h, ay)]
            cy = (ay + far - s * tip) / 2
        p = c.beginPath()
        p.moveTo(pts[0][0], self.y(pts[0][1]))
        for x, y in pts[1:]:
            p.lineTo(x, self.y(y))
        p.close()
        c.setStrokeColorRGB(0, 0, 0)
        c.setLineWidth(0.5)
        c.drawPath(p, stroke=1, fill=0)
        size, lead = 4.3, 5.4
        n = len(lines)
        if direction in ("left", "right"):
            y0 = ay - (n - 1) * lead / 2 + size / 2.8
            for i, s_ in enumerate(lines):
                self.text_center(cx, y0 + i * lead, s_, size)
        else:  # 세로 커넥터: 텍스트를 90° 회전
            x0 = ax - (n - 1) * lead / 2 + size / 2.8
            for i, s_ in enumerate(lines):
                tw = c.stringWidth(s_, "Helvetica", size)
                self.text(x0 + i * lead, cy + tw / 2, s_, size, rot=90)

    def frame(self):
        c = self.c
        c.setStrokeColorRGB(0, 0, 0)
        c.setLineWidth(0.8)
        c.rect(15, 15, W - 30, H - 30)
        # 표제란 (도곽 선 — 배관 아님)
        c.setLineWidth(0.6)
        x0, y0 = W - 260, 15
        c.rect(x0, y0, 245, 60)
        for yy in (35, 55):
            c.line(x0, yy, x0 + 245, yy)
        c.line(x0 + 80, y0, x0 + 80, y0 + 60)
        c.setFont("Helvetica", 6)
        c.drawString(x0 + 5, y0 + 46, "TITLE")
        c.drawString(x0 + 85, y0 + 46, "NITROGEN DISTRIBUTION - PIPING SCHEMATIC")
        c.drawString(x0 + 5, y0 + 26, "DWG NO.")
        c.drawString(x0 + 85, y0 + 26, "SAMPLE-10-PS-0001  (SYNTHETIC)")
        c.drawString(x0 + 5, y0 + 6, "REV")
        c.drawString(x0 + 85, y0 + 6, "A")

    def save(self):
        self.c.showPage()
        self.c.save()


def build(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = out_dir / "sample_n2_distribution.pdf"
    d = Drawing(pdf)
    d.frame()
    gt = {}

    HY = 420  # 메인 헤더 y
    # ── 메인 헤더 ───────────────────────────────────────────
    d.connector(130, HY, "left", ["FROM 10-PK-101", "NITROGEN GENERATOR"], length=90)
    d.pipe(130, HY, 1080, HY, BLUE, 2.0)
    d.connector(1080, HY, "right", ["TO 19-PK-101", "FUTURE CONNECTION"], length=80)
    d.text(462, HY - 4, '4"-10-NG0201-1C01A', 5.5, box=True)
    gt['4"-10-NG0201-1C01A'] = {"from": "10-PK-101", "to": ["19-PK-101"]}

    # ── 헤더 왼쪽 소형 가지 4개 (위로, 세로 커넥터) ─────────────
    users = [("10-PK-102", "COMPRESSOR SEAL"), ("10-PK-103", "PURGE PANEL"),
             ("10-PK-104", "ANALYZER SHELTER"), ("10-PK-105", "UTILITY STATION")]
    for i, (x, (eq, desc)) in enumerate(zip((190, 250, 310, 370), users)):
        tag = f'1"-10-NG020{i + 2}-1C01A'
        d.pipe(x, HY, x, 300, GREEN, 1.2)
        d.connector(x, 300, "up", [f"TO {eq}", desc], length=90, thick=22)
        d.text(x - 3, 395, tag, 4.8, rot=90, box=True)  # 세로 태그
        gt[tag] = {"from": '4"-10-NG0201-1C01A', "to": [eq]}

    # ── 벤트 라인: 헤더와 교차하지만 연결되지 않음 (함정 1) ─────────
    vx = 420
    d.connector(vx, 700, "down", ["FROM 10-VN-001", "VENT HEADER"], length=90, thick=22)
    d.pipe(vx, 700, vx, 300, GRAY, 1.2)
    d.connector(vx, 300, "up", ["TO 10-PK-106", "VENT SILENCER"], length=90, thick=22)
    d.text(vx - 3, 560, '2"-10-VN0301-1C01A', 4.8, rot=90, box=True)
    gt['2"-10-VN0301-1C01A'] = {"from": "10-VN-001", "to": ["10-PK-106"]}

    # ── 서브헤더 4개 × 가지 10개 (전해조 스택 모듈) ───────────────
    subs = [  # (unit, x, 방향)
        (11, 600, "up"), (12, 960, "up"), (13, 640, "down"), (14, 1010, "down"),
    ]
    BL, CL = 70, 80  # 가지 길이, 커넥터 길이
    for unit, x, way in subs:
        s = -1 if way == "up" else 1
        levels = [HY + s * (60 + 60 * k) for k in range(5)]
        end_y = levels[-1] + s * 15
        sub_tag = f'3"-{unit}-NG0210-1C01A'
        d.pipe(x, HY, x, end_y, GREEN, 1.6)
        d.text(x - 3, HY + s * 30 + 27, sub_tag, 4.8, rot=90, box=True)
        gt[sub_tag] = {"from": '4"-10-NG0201-1C01A', "to": ["END"]}
        col = UNIT_COLORS[unit]
        for k, y in enumerate(levels):
            mod = "ABCDE"[k]
            for side, pk in (("left", 101), ("right", 102)):
                sx = -1 if side == "left" else 1
                num = 211 + k * 2 + (0 if side == "left" else 1)
                tag = f'1"-{unit}-NG0{num}-1C01A'
                eq = f"{unit}-PK-{pk}{mod}"
                bx = x + sx * BL
                d.pipe(x, y, bx, y, col, 1.2)
                d.connector(bx, y, side, [f"TO {eq}", "ELECTROLYZER", f"STACK MODULE {mod}"], length=CL)
                cx = (x + bx) / 2
                if unit == 12 and k == 4 and side == "left":
                    continue  # 함정 3: 태그 누락 → 정답에도 넣지 않음 (검토 대상)
                ty = y - 3
                if unit == 14 and k == 2 and side == "right":
                    ty = y + 33  # 함정 2: 아래 라인 쪽으로 치우친 태그
                d.text_center(cx, ty, tag, 4.6, box=True)
                gt[tag] = {"from": sub_tag, "to": [eq]}

    d.save()
    (out_dir / "ground_truth.json").write_text(json.dumps(gt, indent=2, ensure_ascii=False))
    print(f"wrote {pdf} ({len(gt)} tagged lines)")
    return pdf


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "sample"))
