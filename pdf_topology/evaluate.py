"""추출 결과를 정답(ground_truth.json)과 비교해 정확도를 낸다.

사용법: python evaluate.py 도면.pdf ground_truth.json [--baseline] [--mode sld]
  정답에 있는 라인마다 From과 To가 모두 맞으면 정답으로 센다.
"""
import argparse
import json

from extract import BASELINE
from sld import SldTopology
from topology import Topology


def evaluate(pdf, gt_path, cfg=None, verbose=True, mode="pipe"):
    cls = SldTopology if mode == "sld" else Topology
    data = cls(pdf, **(cfg or {})).run().to_dict()
    gt = json.load(open(gt_path, encoding="utf-8"))
    by_tag = {l["tag"]: l for l in data["lines"]}
    ok, misses = 0, []
    for tag, g in gt.items():
        l = by_tag.get(tag)
        want_from = g["from"] if isinstance(g["from"], list) else [g["from"]]
        good = bool(l) and sorted(l["from"]) == sorted(want_from) and sorted(l["to"]) == sorted(g["to"])
        ok += good
        if not good:
            misses.append((tag, g, l))
    flagged_wrong = sum(1 for _, _, l in misses if l and l["confidence"] < 0.9)
    if verbose:
        for tag, g, l in misses:
            got = f"{l['from']} → {l['to']} (신뢰도 {l['confidence']})" if l else "라인 못 찾음"
            print(f"  ✗ {tag}\n      정답 {g['from']} → {g['to']}\n      결과 {got}")
    return ok, len(gt), flagged_wrong, data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("gt")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--mode", choices=["pipe", "sld"], default="pipe")
    a = ap.parse_args()
    runs = [("단선결선도 규칙", {})] if a.mode == "sld" else \
        ([("단순 규칙(baseline)", BASELINE)] if a.baseline else []) + [("개선 규칙", {})]
    for name, cfg in runs:
        print(f"[{name}]")
        ok, n, fw, data = evaluate(a.pdf, a.gt, cfg, mode=a.mode)
        review = sum(1 for l in data["lines"] if l["confidence"] < 0.9)
        print(f"  정확도 {ok}/{n} = {ok / n:.1%} · 검토 표시 라인 {review}개 (오답 중 검토 표시된 것 {fw}개)\n")


if __name__ == "__main__":
    main()
