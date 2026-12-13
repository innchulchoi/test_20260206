"""벡터 PDF 단선결선도(SLD)에서 회로(베이)별 From/To를 추출한다.

배관 계통도(topology.py)와 다른 점
  - 선이 가늘다(0.3pt 안팎). 굵기 대신 '선으로 그린(stroke) 경로'를 도체로 본다.
    채움만 있는 점(접속점)과 굵기 0 선(점선 경계·표 테두리)은 뺀다.
  - 차단기·단로기·변압기·케이블 단말 같은 기기 기호가 도체를 끊는다.
    같은 축 위에서 끊긴 끝과 다음 점을 이어 붙인다(기기 브리지).
  - 라인 태그 대신 모선 위 베이 번호(K1, K2 …)가 회로 이름이다.
  - From = 그 베이가 붙은 모선, To = 모선을 지나지 않고 도체를 따라갔을 때
    그래프 거리가 가장 가까운 '끝 이름표'(예: WIND TURBINE ARRAY, 변압기 정격).

출력은 topology.Topology.to_dict()와 같은 형식이라 extract.py의 검토 화면을 그대로 쓴다.
"""
from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict

import pymupdf

from topology import Edge, Flag, Line

SLD_DEFAULTS = dict(
    min_width=0.3,         # 이 굵기 미만(0 포함)은 도체가 아님: 점선 경계, 표 테두리
    min_len=1.5,           # 이보다 짧은 선은 기호 장식
    snap_tol=1.0,
    axis_tol=0.8,          # 같은 축으로 보는 허용 오차
    bridge_max=45.0,       # 기기 기호가 끊은 틈을 이어 붙이는 최대 길이(pt)
    cap_arm=3.0,
    tick_max=2.5,          # 점선 케이블 눈금 하나의 최대 길이
    tick_gap=6.0,          # 눈금 사이 최대 간격
    tick_min=5,            # 이만큼 이상 이어져야 케이블로 본다
    tick_cable_min=10.0,   # 케이블로 볼 최소 길이           # 끝에 이보다 긴 가로대(접지 기호·끝 막음)가 양쪽으로 있으면 이어 붙이지 않음
    busbar_min_len=200.0,  # 이보다 긴 수평선은 모선 후보
    bay_label_dx=15.0,     # 베이 번호와 모선 분기점의 가로 거리 허용치
    label_radius=40.0,     # 끝 이름표와 도체 점의 최대 거리
    ambiguity_ratio=1.25,  # 2순위 이름표 거리 / 1순위 거리 가 이보다 작으면 '모호'
)
# 베이 번호: K1, H2, H0A 같은 짧은 기호. 기기·계기 기호(P1, QA1, QB2 …)는 뺀다.
BAY_RE = re.compile(r"^(?!P\d|Q[A-Z]?\d)[A-Z]{1,2}\d{1,3}[A-Z]?$")
BUSBAR_RE = re.compile(r"BUS\s*BAR|BUSBAR|\bBUS\b", re.I)
TERMINAL_RE = re.compile(r"ARRAY|TRANSFORMER|COMPOUND|STATION|FEEDER|kV\b|MVA\b|DESTINATION|FUTURE|SPARE|^<[^>]+>$",
                         re.I)
EXCLUDE_RE = re.compile(r"METERING|NOTE|EIRGRID|CUSTOMER|^SEE\b|RATING|DESIGNATOR|LEGEND|DRAWING", re.I)
EXCLUDE_COLORS = [(0.216, 0.867, 0.0), (0.502, 0.502, 0.502)]  # 접속점 초록, 회색 보조선


def _near_color(c, refs, tol=0.05):
    return any(all(abs(a - b) <= tol for a, b in zip(c, r)) for r in refs)


class SldTopology:
    def __init__(self, pdf_path: str, page_no: int = 0, **cfg):
        self.cfg = {**SLD_DEFAULTS, **cfg}
        self.doc = pymupdf.open(pdf_path)
        self.page = self.doc[page_no]
        self.nodes: list[tuple[float, float]] = []
        self.edges: list[Edge] = []
        self.connectors: list = []
        self.tags: list[dict] = []
        self.flags: list[Flag] = []
        self.lines: dict[str, Line] = {}
        self._grid = defaultdict(list)

    # 1. 추출 ---------------------------------------------------------------
    def _extract(self):
        c = self.cfg
        # 회전된 페이지(/Rotate)는 그림·글자 좌표가 회전 전 기준이라, 보이는 방향으로 돌려 놓는다.
        # (돌리지 않으면 가로 모선이 세로선으로 보여 모선을 하나도 못 찾는다)
        rot = self.page.rotation_matrix
        P = (lambda x, y: tuple(pymupdf.Point(x, y) * rot)) if self.page.rotation else (lambda x, y: (x, y))

        def R(b):
            if not self.page.rotation:
                return list(b)
            r = pymupdf.Rect(b) * rot
            r.normalize()
            return [r.x0, r.y0, r.x1, r.y1]

        segs, ticks = [], []
        for path in self.page.get_drawings():
            if "s" not in (path.get("type") or ""):
                continue
            width = path.get("width") or 0
            color = tuple(round(v, 3) for v in (path.get("color") or (0, 0, 0)))
            if _near_color(color, EXCLUDE_COLORS):
                continue
            if width < c["min_width"]:
                # 점선 케이블은 아주 짧은 가로(세로) 눈금을 촘촘히 쌓아 그린 경우가 있다 → 따로 모아 둔다
                for it in path["items"]:
                    if it[0] == "l":
                        a, b = P(it[1].x, it[1].y), P(it[2].x, it[2].y)
                        if math.hypot(b[0] - a[0], b[1] - a[1]) <= c["tick_max"]:
                            ticks.append((a, b, color))
                continue
            for it in path["items"]:
                if it[0] == "l":
                    p, q = it[1], it[2]
                    if math.hypot(q.x - p.x, q.y - p.y) >= c["min_len"]:
                        segs.append((P(p.x, p.y), P(q.x, q.y), color, width))
                elif it[0] == "re":
                    r = it[1]
                    pts = [P(r.x0, r.y0), P(r.x1, r.y0), P(r.x1, r.y1), P(r.x0, r.y1)]
                    for u, v in zip(pts, pts[1:] + pts[:1]):
                        segs.append((u, v, color, width))

        segs += self._tick_cables(ticks)

        # 같은 크기 글자가 위아래로 붙어 있으면 한 이름표로 합친다 (예: WIND / TURBINE ARRAY)
        spans = []
        for b in self.page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                t = " ".join(s["text"].strip() for s in ln["spans"] if s["text"].strip())
                if t:
                    size = max(s["size"] for s in ln["spans"])
                    spans.append({"text": t, "bbox": R(ln["bbox"]), "size": size})
        spans.sort(key=lambda s: (s["bbox"][1], s["bbox"][0]))
        merged = []
        for s in spans:
            for m in merged:
                mb, sb = m["bbox"], s["bbox"]
                same = abs(m["size"] - s["size"]) < 0.5
                cx_m, cx_s = (mb[0] + mb[2]) / 2, (sb[0] + sb[2]) / 2
                if same and abs(cx_m - cx_s) < 30 and 0 <= sb[1] - mb[3] < 0.6 * s["size"]:
                    m["text"] += " " + s["text"]
                    m["bbox"] = [min(mb[0], sb[0]), mb[1], max(mb[2], sb[2]), sb[3]]
                    break
            else:
                merged.append(dict(s))
        return segs, spans, merged

    def _tick_cables(self, ticks):
        """짧은 눈금이 한 줄로 촘촘히 늘어선 것(점선 케이블)을 하나의 케이블 선으로 바꾼다."""
        c = self.cfg
        groups = defaultdict(list)
        for (a, b, color) in ticks:
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if abs(a[1] - b[1]) < 0.2:      # 가로 눈금 → 세로 케이블
                groups[("v", round(mx * 2) / 2, color)].append(my)
            elif abs(a[0] - b[0]) < 0.2:    # 세로 눈금 → 가로 케이블
                groups[("h", round(my * 2) / 2, color)].append(mx)
        out = []
        for (kind, pos, color), vals in groups.items():
            vals.sort()
            # 같은 자리에 겹쳐 그린 눈금은 하나로 (글자·기호 테두리가 눈금처럼 보이는 것 방지)
            vals = [v for i, v in enumerate(vals) if i == 0 or v - vals[i - 1] > 0.3]
            run = [vals[0]]
            for v in vals[1:] + [None]:
                if v is not None and v - run[-1] <= c["tick_gap"]:
                    run.append(v)
                    continue
                if len(run) >= c["tick_min"] and run[-1] - run[0] >= c["tick_cable_min"]:
                    a, b = run[0], run[-1]
                    seg = ((pos, a), (pos, b)) if kind == "v" else ((a, pos), (b, pos))
                    out.append((seg[0], seg[1], color, 0.0))
                if v is not None:
                    run = [v]
        return out

    # 2. 그래프 -------------------------------------------------------------
    def _node(self, x, y):
        tol = self.cfg["snap_tol"]
        gx, gy = int(x // 4), int(y // 4)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self._grid[(gx + dx, gy + dy)]:
                    nx, ny = self.nodes[i]
                    if abs(nx - x) <= tol and abs(ny - y) <= tol:
                        return i
        self.nodes.append((x, y))
        i = len(self.nodes) - 1
        self._grid[(gx, gy)].append(i)
        return i

    def _add_edge(self, a, b, color, width, kind="wire"):
        if a == b or b in self._nbr[a]:
            return
        e = Edge(len(self.edges), a, b, color, width)
        e.kind = kind
        self.edges.append(e)
        self._nbr[a].add(b)
        self._nbr[b].add(a)
        self.adj[a].append(e.id)
        self.adj[b].append(e.id)

    def _build_graph(self, segs):
        tol = self.cfg["snap_tol"]
        self._nbr = defaultdict(set)
        self.adj = defaultdict(list)
        ends = [p for s in segs for p in (s[0], s[1])]
        # 끝점 격자 색인 (T 분기 찾기용)
        idx = defaultdict(list)
        for (x, y) in ends:
            idx[(int(x // 20), int(y // 20))].append((x, y))
        for (p, q, color, width) in segs:
            L = math.hypot(q[0] - p[0], q[1] - p[1])
            x0, x1 = sorted((p[0], q[0]))
            y0, y1 = sorted((p[1], q[1]))
            cuts = []
            for gx in range(int((x0 - tol) // 20), int((x1 + tol) // 20) + 1):
                for gy in range(int((y0 - tol) // 20), int((y1 + tol) // 20) + 1):
                    for (ex, ey) in idx[(gx, gy)]:
                        vx, vy = q[0] - p[0], q[1] - p[1]
                        t = ((ex - p[0]) * vx + (ey - p[1]) * vy) / (L * L)
                        if not (tol / L < t < 1 - tol / L):
                            continue
                        d = abs((ex - p[0]) * vy - (ey - p[1]) * vx) / L
                        if d <= tol:
                            cuts.append((t, (ex, ey)))
            cuts.sort()
            chain = [p] + [c[1] for c in cuts] + [q]
            for u, v in zip(chain, chain[1:]):
                self._add_edge(self._node(*u), self._node(*v), color, width)

    def _axis_dirs(self, n):
        """n에서 나가는 축 방향(0=오른쪽, 1=아래, 2=왼쪽, 3=위) 집합."""
        x, y = self.nodes[n]
        out = set()
        tol = self.cfg["axis_tol"]
        for m in self._nbr[n]:
            mx, my = self.nodes[m]
            if abs(my - y) <= tol and abs(mx - x) > tol:
                out.add(0 if mx > x else 2)
            elif abs(mx - x) <= tol and abs(my - y) > tol:
                out.add(1 if my > y else 3)
        return out

    def _arms(self, n):
        """n에서 각 축 방향으로 뻗은 가장 긴 직접 이웃까지의 길이."""
        x, y = self.nodes[n]
        tol = self.cfg["axis_tol"]
        arm = [0.0, 0.0, 0.0, 0.0]
        for m in self._nbr[n]:
            mx, my = self.nodes[m]
            if abs(my - y) <= tol and abs(mx - x) > tol:
                d = 0 if mx > x else 2
                arm[d] = max(arm[d], abs(mx - x))
            elif abs(mx - x) <= tol and abs(my - y) > tol:
                d = 1 if my > y else 3
                arm[d] = max(arm[d], abs(my - y))
        return arm

    def _run_len(self, n, d):
        """n으로 d 방향에서 들어오는 일직선 줄기(이미 이은 다리 포함)의 길이."""
        tol = self.cfg["axis_tol"]
        total, cur, seen = 0.0, n, {n}
        while True:
            x, y = self.nodes[cur]
            nxt = None
            for m in self._nbr[cur]:
                if m in seen:
                    continue
                mx, my = self.nodes[m]
                if d in (0, 2) and abs(my - y) <= tol and ((mx > x) if d == 0 else (mx < x)):
                    nxt = m
                elif d in (1, 3) and abs(mx - x) <= tol and ((my > y) if d == 1 else (my < y)):
                    nxt = m
                if nxt is not None:
                    break
            if nxt is None:
                return total
            mx, my = self.nodes[nxt]
            total += math.hypot(mx - x, my - y)
            seen.add(nxt)
            cur = nxt

    def _bridge(self):
        """기기 기호가 끊은 축 방향 틈을 잇는다. 새로 생긴 다리에서 다시 이어 갈 수 있어 반복한다."""
        c = self.cfg
        tol, gap = c["axis_tol"], c["bridge_max"]
        added = 0
        for _ in range(6):
            new = []
            for n in list(self.adj):
                dirs = self._axis_dirs(n)
                x, y = self.nodes[n]
                for d in dirs:
                    go = (d + 2) % 4  # 들어온 선의 반대편으로 이어 간다
                    if go in dirs:
                        continue
                    # 선 끝을 가로지르는 막대가 양쪽으로 길게 있으면 접지 기호나 끝 막음이다.
                    # 그 너머는 다른 회로라서 잇지 않는다. (단로기 접점 눈금은 짧아서 통과)
                    arm = self._arms(n)
                    if min(arm[(go + 1) % 4], arm[(go + 3) % 4]) >= c["cap_arm"]:
                        continue
                    best = None
                    for m in self.adj:
                        if m == n:
                            continue
                        mx, my = self.nodes[m]
                        if go in (0, 2):
                            if abs(my - y) > tol:
                                continue
                            along = (mx - x) if go == 0 else (x - mx)
                        else:
                            if abs(mx - x) > tol:
                                continue
                            along = (my - y) if go == 1 else (y - my)
                        if tol < along <= gap and (best is None or along < best[0]):
                            best = (along, m)
                    # 틈은 들어온 줄기보다 길 수 없다: 짧은 기호 꼬리(접점 막대 등)끼리 멀리 잇지 않게
                    if best and (go + 2) % 4 not in self._axis_dirs(best[1]) \
                            and best[0] <= self._run_len(n, d):
                        new.append((n, best[1]))
            fresh = [(a, b) for a, b in new if b not in self._nbr[a]]
            if not fresh:
                break
            for a, b in fresh:
                self._add_edge(a, b, (0, 0, 0), 0.0, kind="device")
                added += 1
        return added

    # 3. 모선·베이·끝 이름표 -------------------------------------------------
    def _find_busbars(self, merged):
        c = self.cfg
        bars = []
        for e in self.edges:
            if getattr(e, "kind", "wire") != "wire":
                continue  # 모선 구분 개폐기를 이은 다리는 모선이 아님 → A1/A2 같은 구간이 나뉨
            (ax, ay), (bx, by) = self.nodes[e.a], self.nodes[e.b]
            if abs(ay - by) <= c["axis_tol"]:
                bars.append((min(ax, bx), max(ax, bx), ay, e))
        # 같은 높이의 수평 엣지를 하나의 모선으로 묶는다
        rows = defaultdict(list)
        for x0, x1, y, e in bars:
            rows[round(y)].append((x0, x1, e))
        self.busbars = []
        for y, items in rows.items():
            items.sort(key=lambda t: t[0])
            run = [items[0]]
            for it in items[1:]:
                if it[0] <= run[-1][1] + c["snap_tol"]:
                    run.append(it)
                else:
                    self._maybe_busbar(run, y, merged)
                    run = [it]
            self._maybe_busbar(run, y, merged)

    def _maybe_busbar(self, run, y, merged):
        x0, x1 = run[0][0], max(r[1] for r in run)
        if x1 - x0 < self.cfg["busbar_min_len"]:
            return
        nodes = {n for _, _, e in run for n in (e.a, e.b)}
        # 이름표는 모선 위·아래 가까이, 모선 양 끝에서 60pt 안 (끝 바깥에 써 두는 도면도 있음)
        name, best = None, None
        for t in merged:
            b = t["bbox"]
            if not BUSBAR_RE.search(t["text"]):
                continue
            dy = abs((b[1] + b[3]) / 2 - y)
            if dy < 15 and b[2] >= x0 - 60 and b[0] <= x1 + 60 and (best is None or dy < best):
                name, best = t["text"], dy
        self.busbars.append({"y": y, "x0": x0, "x1": x1, "nodes": nodes,
                             "edges": {e.id for _, _, e in run}, "name": name or f"BUSBAR@y{y:.0f}"})

    def _graph_dist(self, start, banned_edges):
        dist = {start: 0.0}
        pq = [(0.0, start)]
        while pq:
            d, n = heapq.heappop(pq)
            if d > dist.get(n, 1e18):
                continue
            for eid in self.adj[n]:
                if eid in banned_edges:
                    continue
                e = self.edges[eid]
                m = e.b if e.a == n else e.a
                (ax, ay), (bx, by) = self.nodes[n], self.nodes[m]
                nd = d + math.hypot(bx - ax, by - ay)
                if nd < dist.get(m, 1e18):
                    dist[m] = nd
                    heapq.heappush(pq, (nd, m))
        return dist

    def _terminals(self, merged):
        out = []
        for t in merged:
            if TERMINAL_RE.search(t["text"]) and not EXCLUDE_RE.search(t["text"]) \
                    and not BUSBAR_RE.search(t["text"]) and len(t["text"]) < 60:
                out.append(t)
        return out

    def _bays(self, spans, merged):
        c = self.cfg
        terms = self._terminals(merged)
        # 1) 베이 번호 → 모선 분기점
        #    이중 모선(A·B)이면 한 베이가 두 모선에 붙으므로, 가로 거리 안의 분기점을 모두 모은다.
        bus_tokens = {bus["name"].split()[0] for bus in self.busbars}
        bays = []
        for s in spans:
            if not BAY_RE.match(s["text"]) or s["text"] in bus_tokens:
                continue
            b = s["bbox"]
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            starts, buses = [], []
            for bus in self.busbars:
                if not (bus["x0"] - 5 <= cx <= bus["x1"] + 5) or abs(cy - bus["y"]) > 30:
                    continue
                for n in bus["nodes"]:
                    x, y = self.nodes[n]
                    # 모선에서 위나 아래로 갈라지는 분기점만
                    if {1, 3} & self._axis_dirs(n) and abs(x - cx) <= c["bay_label_dx"]:
                        starts.append(n)
                        if bus not in buses:
                            buses.append(bus)
            tag = s["text"]
            self.tags.append({"tag": tag, "bbox": tuple(b), "edge": None})
            if not starts:
                # 모선 구분 개폐기(H0A 등)처럼 회로가 아닌 번호도 있어 '참고'로만 남긴다
                self.flags.append(Flag("info", "BAY_UNMATCHED",
                                       f"{tag}: 모선 분기점을 찾지 못함", cx, cy, tag))
                continue
            banned = set().union(*(bus["edges"] for bus in self.busbars))
            dist = {}
            for st in starts:
                for n, d in self._graph_dist(st, banned).items():
                    dist[n] = min(d, dist.get(n, 1e18))
            names = sorted({bus["name"] for bus in buses})
            bays.append((tag, starts, names, banned, dist, cx, cy))

        # 2) 끝 이름표마다 '가장 가까운 도체 점' 하나에만 붙인다.
        #    (이웃 베이의 접지 스위치 가지가 더 가까이 지나가도 그 베이 것으로 오인하지 않게)
        pool = set()
        for _, _, _, _, dist, _, _ in bays:
            pool |= set(dist)
        for bus in self.busbars:
            pool |= bus["nodes"]
        anchors = []
        for t in terms:
            tb = t["bbox"]
            near = None
            for n in pool:
                x, y = self.nodes[n]
                g = math.hypot(max(tb[0] - x, 0, x - tb[2]), max(tb[1] - y, 0, y - tb[3]))
                if g <= c["label_radius"] and (near is None or g < near[0]):
                    near = (g, n)
            if near:
                anchors.append((near[1], near[0], t["text"]))

        # 3) 베이마다 모선을 지나지 않고 닿는 이름표 중 그래프 거리가 가장 가까운 것
        for tag, starts, names, banned, dist, cx, cy in bays:
            cands = sorted((dist[n] + g, n, name) for n, g, name in anchors if n in dist)
            sx, sy = self.nodes[starts[0]]
            line = Line(tag, sorted({eid for n in dist for eid in self.adj[n] if eid not in banned}))
            line.from_ = names
            fx = []
            if not cands:
                line.to = ["END"]
                fx.append(Flag("error", "NO_TERMINAL", f"{tag}: 도체 끝에서 이름표를 찾지 못함", sx, sy, tag))
            else:
                d1, n1, name1 = cands[0]
                line.to = [name1]
                others = [cd for cd in cands[1:] if cd[2] != name1]
                if others and others[0][0] < d1 * c["ambiguity_ratio"]:
                    x, y = self.nodes[n1]
                    fx.append(Flag("warn", "TERMINAL_AMBIGUOUS",
                                   f"{tag}: 끝 이름표 후보가 둘 ({name1} / {others[0][2]})", x, y, tag))
            for eid in line.edges:
                if self.edges[eid].tag is None:
                    self.edges[eid].tag = tag
                    self.edges[eid].tag_source = "propagated"
            self.flags += fx
            penalty = {"error": 0.5, "warn": 0.25, "info": 0.05}
            line.confidence = max(0.0, 1.0 - sum(penalty[f.level] for f in fx))
            line.flags = fx
            if tag in self.lines:
                self.flags.append(Flag("warn", "TAG_DUPLICATE", f"{tag}: 같은 베이 번호가 두 번", cx, cy, tag))
            self.lines[tag] = line

    # 실행 ------------------------------------------------------------------
    def run(self):
        segs, spans, merged = self._extract()
        self._build_graph(segs)
        self.n_bridges = self._bridge()
        self._find_busbars(merged)
        if not self.busbars:
            r = self.page.rect
            self.flags.append(Flag("error", "NO_BUSBAR", "모선(긴 수평 도체)을 찾지 못함",
                                   r.width / 2, r.height / 2))
        self._bays(spans, merged)
        if not self.lines:
            r = self.page.rect
            self.flags.append(Flag("error", "NO_LINES", "베이 번호와 이어진 회로를 하나도 찾지 못함",
                                   r.width / 2, r.height / 2))
        return self

    def to_dict(self):
        r = self.page.rect
        return {
            "page": {"width": r.width, "height": r.height},
            "nodes": [list(p) for p in self.nodes],
            "edges": [{"id": e.id, "a": e.a, "b": e.b, "tag": e.tag, "tag_source": e.tag_source,
                       "width": e.width} for e in self.edges],
            "connectors": [],
            "tags": self.tags,
            "lines": [{"tag": l.tag, "from": l.from_, "to": l.to, "confidence": round(l.confidence, 2),
                       "edges": l.edges, "flags": [f.code for f in l.flags]}
                      for l in sorted(self.lines.values(), key=lambda l: l.tag)],
            "flags": [f.__dict__ for f in self.flags],
            "mode": "sld",
        }
