"""PDF 배관 계통도 → 라인별 From/To 추출 + 검토용 HTML 뷰어 생성.

사용법:
  python extract.py 도면.pdf -o out/            # lines.json, lines.csv, review.html
  python extract.py 도면.pdf --baseline          # 개선 규칙을 끈 단순 버전으로 실행
  python extract.py 단선결선도.pdf --mode sld    # 전기 단선결선도: 베이(K1…)별 모선 → 끝 이름표
"""
import argparse
import base64
import csv
import json
from pathlib import Path

from sld import SldTopology
from topology import Topology

BASELINE = dict(rule_crossing_is_not_junction=False,
                rule_greedy_tag_assignment=False,
                rule_cross_node_width=False)


def write_outputs(topo: Topology, out: Path, title: str):
    out.mkdir(parents=True, exist_ok=True)
    data = topo.to_dict()
    (out / "lines.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))

    with open(out / "lines.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["line_tag", "from", "to", "confidence", "flags"])
        for l in data["lines"]:
            w.writerow([l["tag"], " | ".join(l["from"]), " | ".join(l["to"]),
                        l["confidence"], " ".join(l["flags"])])

    zoom = 2.0
    png = topo.page.get_pixmap(matrix=__import__("pymupdf").Matrix(zoom, zoom)).tobytes("png")
    tpl = (Path(__file__).parent / "review_template.html").read_text(encoding="utf-8")
    html = (tpl.replace("__TITLE__", title)
               .replace("__IMG__", "data:image/png;base64," + base64.b64encode(png).decode())
               .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
    (out / "review.html").write_text(html, encoding="utf-8")
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", default="out")
    ap.add_argument("--page", type=int, default=0)
    ap.add_argument("--baseline", action="store_true", help="개선 규칙을 끈 단순 버전 (배관 모드)")
    ap.add_argument("--mode", choices=["pipe", "sld"], default="pipe",
                    help="pipe: 배관 계통도(기본), sld: 전기 단선결선도")
    a = ap.parse_args()
    if a.mode == "sld":
        topo = SldTopology(a.pdf, a.page).run()
    else:
        cfg = BASELINE if a.baseline else {}
        topo = Topology(a.pdf, a.page, **cfg).run()
    data = write_outputs(topo, Path(a.out), Path(a.pdf).name)
    n = len(data["lines"])
    review = sum(1 for l in data["lines"] if l["confidence"] < 0.9)
    print(f"라인 {n}개 추출, 검토 필요 {review}개, 플래그 {len(data['flags'])}개 → {a.out}/")
    for f in data["flags"]:
        if f["code"] in ("NO_LINES", "NO_PIPES", "NO_BUSBAR"):
            print(f"  ! {f['message']}")


if __name__ == "__main__":
    main()
