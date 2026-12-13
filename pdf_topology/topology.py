"""벡터 PDF 배관 계통도에서 라인 태그별 From/To(토폴로지)를 추출한다.

파이프라인
  1. 추출   : PDF 벡터 경로(선)와 텍스트(좌표 포함)를 읽는다.
  2. 분류   : 선 굵기로 배관/비배관을 나누고, 오각형 닫힌 경로를 off-page 커넥터로 본다.
  3. 그래프 : 끝점을 스냅해 노드로 만들고, 끝점이 다른 선의 중간에 닿으면(T 분기) 그 선을 쪼갠다.
              선끼리 중간에서 '교차'만 하는 것은 연결로 보지 않는다.
  4. 태그   : 정규식으로 라인 태그를 찾고, 방향이 같은 가장 가까운 배관 엣지에 붙인다
              (거리 오름차순 탐욕 배정 → 한 라인에 두 태그가 몰리면 다음 후보로).
  5. 전파   : 태그 엣지에서 '일직선으로 이어지는' 태그 없는 엣지로 태그를 넓힌다.
  6. 방향   : 'FROM' 커넥터를 출발점으로 BFS 해서 흐름 방향을 정한다.
  7. From/To: 라인 양 끝점이 커넥터인지, 다른 라인 위인지, 막힌 끝인지 판정한다.
  8. 플래그 : 확신이 낮은 곳(태그 누락·모호·방향 불명 등)을 검토 대상으로 표시한다.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

import pymupdf

# ── 설정값 (도면 표준에 맞게 조정) ─────────────────────────────
DEFAULTS = dict(
    pipe_min_width=1.0,      # 이 굵기 이상의 선만 배관으로 본다
    snap_tol=2.0,            # 끝점 병합 허용 오차(pt)
    connector_tol=3.0,       # 배관 끝점-커넥터 거리 허용치
    tag_max_dist=40.0,       # 태그-배관 최대 거리
    tag_overlap_margin=6.0,  # 태그 투영이 엣지 범위를 벗어나도 되는 여유
    ambiguity_ratio=1.6,     # 2순위 후보 거리 / 1순위 거리 가 이보다 작으면 '모호'
    collinear_deg=5.0,
    # 규칙 스위치 (False로 끄면 '1일 차' 수준의 단순 규칙)
    rule_crossing_is_not_junction=True,  # 중간끼리 교차는 연결 아님
    rule_greedy_tag_assignment=True,     # 한 배관에 태그 하나, 밀리면 다음 후보
    rule_cross_node_width=True,          # 십자 노드에서는 굵은 배관만 직진
)
TAG_RE = re.compile(r'\d+(?:-\d/\d)?"-\d{2}-[A-Z]{2}\d{4}-[A-Z0-9]+')
EQUIP_RE = re.compile(r"\b\d{2}-[A-Z]{2,3}-\d{3}[A-Z]?\b")


@dataclass
class Edge:
    id: int
    a: int  # node id
    b: int
    color: tuple
    width: float
    tag: str | None = None
    tag_source: str = ""  # "direct" | "propagated" | ""


@dataclass
class Connector:
    id: int
    bbox: tuple
    text: str
    kind: str          # "source" | "sink" | "unknown"
    equipment: str | None
    node: int | None = None


@dataclass
class Flag:
    level: str   # "error" | "warn" | "info"
    code: str
    message: str
    x: float
    y: float
    tag: str | None = None


@dataclass
class Line:
    tag: str
    edges: list
    from_: list = field(default_factory=list)
    to: list = field(default_factory=list)
    confidence: float = 1.0
    flags: list = field(default_factory=list)


# ── 기하 유틸 ──────────────────────────────────────────────
def _dist_point_seg(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - ax, py - ay), 0.0
    t = ((px - ax) * dx + (py - ay) * dy) / L2
    tc = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + tc * dx), py - (ay + tc * dy)), t


def _intersect(p, q, r, s):
    """두 선분이 서로의 '중간'에서 교차하면 (t, 교점)을 돌려준다."""
    (x1, y1), (x2, y2), (x3, y3), (x4, y4) = p, q, r, s
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(den) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / den
    if 0.01 < t < 0.99 and 0.01 < u < 0.99:
        return (t, (x1 + t * (x2 - x1), y1 + t * (y2 - y1)))
    return None


def _angle(ax, ay, bx, by):
    return math.degrees(math.atan2(by - ay, bx - ax)) % 180.0


def _orientation(ax, ay, bx, by):
    ang = _angle(ax, ay, bx, by)
    if ang < 10 or ang > 170:
        return "h"
    if 80 < ang < 100:
        return "v"
    return "d"


class Topology:
    def __init__(self, pdf_path: str, page_no: int = 0, **cfg):
        self.cfg = {**DEFAULTS, **cfg}
        self.doc = pymupdf.open(pdf_path)
        self.page = self.doc[page_no]
        self.nodes: list[tuple[float, float]] = []
        self.edges: list[Edge] = []
        self.connectors: list[Connector] = []
        self.tags: list[dict] = []
        self.flags: list[Flag] = []
        self.lines: dict[str, Line] = {}

    # 1~2. 추출 & 분류 ---------------------------------------------------
    def _extract(self):
        segs, polys = [], []
        for path in self.page.get_drawings():
            items = path["items"]
            width = path.get("width") or 0
            color = tuple(round(c, 3) for c in (path.get("color") or (0, 0, 0)))
            if path.get("closePath") or (len(items) >= 4 and all(i[0] == "l" for i in items)
                                         and items[0][1] == items[-1][2]):
                if all(i[0] == "l" for i in items) and len(items) in (4, 5):
                    polys.append([(i[1].x, i[1].y) for i in items])
                    continue
            if width < self.cfg["pipe_min_width"]:
                continue
            for it in items:
                if it[0] == "l":
                    p, q = it[1], it[2]
                    if math.hypot(q.x - p.x, q.y - p.y) > 0.5:
                        segs.append(((p.x, p.y), (q.x, q.y), color, width))

        texts = []
        for b in self.page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                t = "".join(s["text"] for s in ln["spans"]).strip()
                if t:
                    texts.append({"text": t, "bbox": tuple(ln["bbox"]), "dir": tuple(ln["dir"])})
        return segs, polys, texts

    def _make_connectors(self, polys, texts):
        for pts in polys:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            bb = (min(xs), min(ys), max(xs), max(ys))
            if len(pts) != 5:  # 오각형만 커넥터로 (사각형 = 태그 박스 등)
                continue
            inside = [t for t in texts
                      if bb[0] - 1 <= (t["bbox"][0] + t["bbox"][2]) / 2 <= bb[2] + 1
                      and bb[1] - 1 <= (t["bbox"][1] + t["bbox"][3]) / 2 <= bb[3] + 1]
            # 회전 텍스트는 x 순, 가로 텍스트는 y 순으로 읽는다
            inside.sort(key=lambda t: (t["bbox"][0], t["bbox"][1]) if abs(t["dir"][0]) < 0.5
                        else (t["bbox"][1], t["bbox"][0]))
            text = " / ".join(t["text"] for t in inside)
            up = text.upper()
            kind = "source" if up.startswith("FROM") else "sink" if up.startswith("TO") else "unknown"
            m = EQUIP_RE.search(up)
            self.connectors.append(Connector(len(self.connectors), bb, text, kind, m.group(0) if m else None))

    # 3. 그래프 -----------------------------------------------------------
    def _node(self, x, y):
        tol = self.cfg["snap_tol"]
        for i, (nx, ny) in enumerate(self.nodes):
            if abs(nx - x) <= tol and abs(ny - y) <= tol:
                return i
        self.nodes.append((x, y))
        return len(self.nodes) - 1

    def _build_graph(self, segs):
        tol = self.cfg["snap_tol"]
        endpoints = [p for s in segs for p in (s[0], s[1])]
        for (p, q, color, width) in segs:
            # 이 선의 '중간'에 닿는 다른 선의 끝점 → T 분기점으로 쪼갠다
            cuts = []
            for (ex, ey) in endpoints:
                d, t = _dist_point_seg(ex, ey, p[0], p[1], q[0], q[1])
                L = math.hypot(q[0] - p[0], q[1] - p[1])
                if d <= tol and tol / L < t < 1 - tol / L:
                    cuts.append((t, (ex, ey)))
            if not self.cfg["rule_crossing_is_not_junction"]:
                for (p2, q2, _, _) in segs:
                    x = _intersect(p, q, p2, q2)
                    if x:
                        cuts.append(x)
            cuts.sort()
            chain = [p] + [c[1] for c in cuts] + [q]
            for u, v in zip(chain, chain[1:]):
                a, b = self._node(*u), self._node(*v)
                if a != b and not any({e.a, e.b} == {a, b} for e in self.edges):
                    self.edges.append(Edge(len(self.edges), a, b, color, width))
        self.adj = defaultdict(list)
        for e in self.edges:
            self.adj[e.a].append(e.id)
            self.adj[e.b].append(e.id)

        # 커넥터 부착: 끝점(차수 1)이 커넥터 상자에 닿으면 연결
        ctol = self.cfg["connector_tol"]
        for n, eids in self.adj.items():
            if len(eids) != 1:
                continue
            x, y = self.nodes[n]
            for c in self.connectors:
                x0, y0, x1, y1 = c.bbox
                if x0 - ctol <= x <= x1 + ctol and y0 - ctol <= y <= y1 + ctol:
                    c.node = n
                    break

    def _edge_xy(self, e):
        (ax, ay), (bx, by) = self.nodes[e.a], self.nodes[e.b]
        return ax, ay, bx, by

    def _collinear(self, e1, e2):
        a1 = _angle(*self._edge_xy(e1))
        a2 = _angle(*self._edge_xy(e2))
        d = abs(a1 - a2)
        return min(d, 180 - d) <= self.cfg["collinear_deg"]

    # 4. 태그 배정 ----------------------------------------------------------
    def _assign_tags(self, texts):
        cfg = self.cfg
        for t in texts:
            m = TAG_RE.search(t["text"])
            if not m:
                continue
            x0, y0, x1, y1 = t["bbox"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            horiz = abs(t["dir"][0]) >= 0.7
            cands = []
            for e in self.edges:
                ax, ay, bx, by = self._edge_xy(e)
                ori = _orientation(ax, ay, bx, by)
                if ori != ("h" if horiz else "v"):
                    continue
                d, _ = _dist_point_seg(cx, cy, ax, ay, bx, by)
                # 태그 범위가 엣지 범위와 겹쳐야 후보
                mg = cfg["tag_overlap_margin"]
                if horiz and (x1 < min(ax, bx) - mg or x0 > max(ax, bx) + mg):
                    continue
                if not horiz and (y1 < min(ay, by) - mg or y0 > max(ay, by) + mg):
                    continue
                perp = abs(cy - ay) if horiz else abs(cx - ax)
                if perp <= cfg["tag_max_dist"]:
                    cands.append((perp, e.id))
            cands.sort()
            self.tags.append({"tag": m.group(0), "bbox": t["bbox"], "center": (cx, cy), "cands": cands})

        # 거리 오름차순 탐욕 배정: 한 엣지에는 태그 하나
        pairs = sorted((d, i, eid) for i, tg in enumerate(self.tags) for d, eid in tg["cands"])
        taken_edge, done = {}, set()
        for d, i, eid in pairs:
            if i in done or (eid in taken_edge and self.cfg["rule_greedy_tag_assignment"]):
                continue
            if eid in taken_edge:  # 단순 규칙: 가장 가까운 배관만 보므로 이미 찬 배관이면 태그를 버린다
                old = self.tags[taken_edge[eid]]
                cx, cy = self.tags[i]["center"]
                self.flags.append(Flag("error", "TAG_CONFLICT", f"{old['tag']}와 {self.tags[i]['tag']}가 같은 배관에 붙음",
                                       cx, cy, self.tags[i]["tag"]))
                done.add(i)
                continue
            tg = self.tags[i]
            self.edges[eid].tag = tg["tag"]
            self.edges[eid].tag_source = "direct"
            taken_edge[eid] = i
            done.add(i)
            tg["edge"] = eid
            tg["dist"] = d
            rank = [c[1] for c in tg["cands"]].index(eid)
            cx, cy = tg["center"]
            if rank > 0:
                self.flags.append(Flag("warn", "TAG_REASSIGNED",
                                       f"{tg['tag']}: 가장 가까운 배관이 다른 태그에 배정돼 {rank + 1}순위 후보에 붙임 "
                                       f"(거리 {d:.0f}pt)", cx, cy, tg["tag"]))
            elif len(tg["cands"]) > 1:
                d2 = tg["cands"][1][0]
                e1, e2 = self.edges[eid], self.edges[tg["cands"][1][1]]
                if d2 < d * cfg["ambiguity_ratio"] + 2 and not self._same_infinite_line(e1, e2):
                    self.flags.append(Flag("warn", "TAG_AMBIGUOUS",
                                           f"{tg['tag']}: 후보 배관 2개가 비슷한 거리({d:.0f} vs {d2:.0f}pt)",
                                           cx, cy, tg["tag"]))
        for i, tg in enumerate(self.tags):
            if i not in done:
                cx, cy = tg["center"]
                self.flags.append(Flag("error", "TAG_UNMATCHED", f"{tg['tag']}: 붙일 배관을 찾지 못함",
                                       cx, cy, tg["tag"]))

    def _same_infinite_line(self, e1, e2):
        if not self._collinear(e1, e2):
            return False
        ax, ay, bx, by = self._edge_xy(e1)
        cx, cy, _, _ = self._edge_xy(e2)
        L = math.hypot(bx - ax, by - ay) or 1
        return abs((bx - ax) * (ay - cy) - (ax - cx) * (by - ay)) / L <= self.cfg["snap_tol"]

    # 5. 태그 전파 ----------------------------------------------------------
    def _may_pass(self, e, n):
        """십자(4방향) 노드에서는 가로지르는 배관보다 굵거나 같은 배관만 직진한다.
        (작은 가지끼리 십자 노드를 건너 같은 라인으로 이어지는 오류 방지)"""
        if len(self.adj[n]) < 4 or not self.cfg["rule_cross_node_width"]:
            return True
        perp = [self.edges[o] for o in self.adj[n]
                if o != e.id and not self._collinear(e, self.edges[o])]
        return all(e.width >= p.width - 1e-6 for p in perp)

    def _propagate(self):
        q = deque(e.id for e in self.edges if e.tag)
        while q:
            eid = q.popleft()
            e = self.edges[eid]
            for n in (e.a, e.b):
                for oid in self.adj[n]:
                    o = self.edges[oid]
                    if oid == eid or not self._collinear(e, o):
                        continue
                    if not self._may_pass(e, n):
                        continue
                    if o.tag is None:
                        o.tag, o.tag_source = e.tag, "propagated"
                        q.append(oid)
                    elif o.tag != e.tag and len(self.adj[n]) == 2:
                        x, y = self.nodes[n]
                        self.flags.append(Flag("error", "TAG_CONFLICT",
                                               f"한 직선 배관에 서로 다른 태그 {e.tag} / {o.tag}", x, y, e.tag))
        # 남은 태그 없는 엣지 → 일직선 묶음마다 'UNTAGGED-n' 라인으로
        k = 0
        for e in self.edges:
            if e.tag:
                continue
            k += 1
            name = f"UNTAGGED-{k}"
            stack = [e.id]
            while stack:
                cur = self.edges[stack.pop()]
                if cur.tag:
                    continue
                cur.tag, cur.tag_source = name, "none"
                for n in (cur.a, cur.b):
                    stack += [oid for oid in self.adj[n]
                              if not self.edges[oid].tag and self._collinear(cur, self.edges[oid])]
            ax, ay, bx, by = self._edge_xy(e)
            self.flags.append(Flag("error", "LINE_UNTAGGED", "태그가 없는 배관 구간 — 라인 번호 확인 필요",
                                   (ax + bx) / 2, (ay + by) / 2, name))

    # 6. 흐름 방향 ----------------------------------------------------------
    def _flow_distance(self):
        dist = {}
        q = deque()
        for c in self.connectors:
            if c.kind == "source" and c.node is not None:
                dist[c.node] = 0
                q.append(c.node)
        while q:
            n = q.popleft()
            for eid in self.adj[n]:
                e = self.edges[eid]
                m = e.b if e.a == n else e.a
                if m not in dist:
                    dist[m] = dist[n] + 1
                    q.append(m)
        self.dist = dist

    # 7. From/To ------------------------------------------------------------
    def _endpoint_desc(self, n, line_tag, upstream):
        """노드 n이 라인의 끝일 때 그쪽에 무엇이 있는지."""
        conn = next((c for c in self.connectors if c.node == n), None)
        if conn:
            return [conn.equipment or conn.text], conn
        others = [self.edges[o] for o in self.adj[n] if self.edges[o].tag != line_tag]
        if not others:
            return ["END"], None
        if upstream:
            # 상류 쪽: 이 노드로 흘러 들어오는(출발점에 더 가까운) 다른 라인
            def updist(e):
                m = e.b if e.a == n else e.a
                return self.dist.get(m, math.inf)
            best = min(others, key=updist)
            return [best.tag], None
        return sorted({o.tag for o in others}), None

    def _build_lines(self):
        groups = defaultdict(list)
        for e in self.edges:
            groups[e.tag].append(e.id)
        for tag, eids in groups.items():
            line = Line(tag, eids)
            deg = defaultdict(int)
            for eid in eids:
                e = self.edges[eid]
                deg[e.a] += 1
                deg[e.b] += 1
            ends = [n for n, d in deg.items() if d == 1]
            fx = [f for f in self.flags if f.tag == tag]
            if len(ends) != 2:
                x, y = self.nodes[self.edges[eids[0]].a]
                f = Flag("warn", "LINE_SHAPE", f"{tag}: 라인이 한 줄로 이어지지 않음 (끝점 {len(ends)}개)", x, y, tag)
                self.flags.append(f)
                fx.append(f)
            if ends:
                known = [n for n in ends if n in self.dist]
                if known:
                    up = min(known, key=lambda n: self.dist[n])
                else:
                    up = min(ends, key=lambda n: self.nodes[n])  # 왼쪽/위쪽을 상류로 가정
                    x, y = self.nodes[up]
                    f = Flag("warn", "FLOW_UNKNOWN", f"{tag}: 출발 커넥터와 연결되지 않아 흐름 방향 추정", x, y, tag)
                    self.flags.append(f)
                    fx.append(f)
                line.from_, _ = self._endpoint_desc(up, tag, upstream=True)
                tos = []
                for n in ends:
                    if n == up:
                        continue
                    d, _ = self._endpoint_desc(n, tag, upstream=False)
                    tos += d
                line.to = tos
                if "END" in tos:
                    for n in ends:
                        if n != up and not any(c.node == n for c in self.connectors):
                            x, y = self.nodes[n]
                            f = Flag("info", "DEAD_END", f"{tag}: 커넥터 없이 끝남 (캡/플랜지 확인)", x, y, tag)
                            self.flags.append(f)
                            fx.append(f)
            penalty = {"error": 0.5, "warn": 0.25, "info": 0.05}
            line.confidence = max(0.0, 1.0 - sum(penalty[f.level] for f in fx))
            line.flags = fx
            self.lines[tag] = line

    # 실행 ------------------------------------------------------------------
    def run(self):
        segs, polys, texts = self._extract()
        self._make_connectors(polys, texts)
        self._build_graph(segs)
        self._assign_tags(texts)
        self._propagate()
        self._flow_distance()
        self._build_lines()
        r = self.page.rect
        if not self.edges:
            self.flags.append(Flag("error", "NO_PIPES",
                                   f"배관으로 볼 선이 없음 (굵기 {self.cfg['pipe_min_width']}pt 이상 선 0개). "
                                   "선 굵기 기준을 낮추거나, 단선결선도라면 --mode sld 를 쓰세요",
                                   r.width / 2, r.height / 2))
        if not self.tags:
            self.flags.append(Flag("error", "NO_LINES", "라인 태그 형식(TAG_RE)에 맞는 글자가 없음. "
                                   "사내 라인 번호 체계에 맞게 TAG_RE 를 고치세요",
                                   r.width / 2, r.height / 2))
        return self

    def to_dict(self):
        r = self.page.rect
        return {
            "page": {"width": r.width, "height": r.height},
            "nodes": [list(p) for p in self.nodes],
            "edges": [{"id": e.id, "a": e.a, "b": e.b, "tag": e.tag, "tag_source": e.tag_source,
                       "width": e.width} for e in self.edges],
            "connectors": [{"id": c.id, "bbox": c.bbox, "text": c.text, "kind": c.kind,
                            "equipment": c.equipment, "node": c.node} for c in self.connectors],
            "tags": [{"tag": t["tag"], "bbox": t["bbox"], "edge": t.get("edge")} for t in self.tags],
            "lines": [{"tag": l.tag, "from": l.from_, "to": l.to, "confidence": round(l.confidence, 2),
                       "edges": l.edges, "flags": [f.code for f in l.flags]}
                      for l in sorted(self.lines.values(), key=lambda l: l.tag)],
            "flags": [f.__dict__ for f in self.flags],
        }
