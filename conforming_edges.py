"""Conform shared cut nodes after floating-point polygon overlays.

An overlay can compute the SAME source-edge/cut intersection a few ulps apart
on its two sides, leaving a zero-width slit in an otherwise valid coverage.
Rebuild common nodes from source edges and fixed-direction cut ordinates, node
both sides identically, and validate the result independently. Source vertices
are protected; no precision grid, buffer, cartographic snapping or rasterization
is used. Local-branch results are conformed before acceptance; the fast path
also uses this if its strict boundary audit detects roundoff. Every coordinate
displacement is bounded and every part's area is independently rechecked.
"""
from .i18n import tr
import math
from collections import defaultdict
from .geometry_audit import _segments, _Index, _covered, _bounds
from .split_engine import SplitError


def _distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def conform_partition(backend, source, geometries, direction, tick=lambda: None):
    source_segments = list(_segments(backend, source))
    bbox = _bounds(source_segments)
    span = max(bbox[2]-bbox[0], bbox[3]-bbox[1])
    scale = max(abs(v) for v in bbox)
    epsilon = max(span*2e-11, scale*8e-14, 1e-12)
    strict = max(span*2e-11, scale*4e-15, 1e-12)
    source_index = _Index(list(source_segments))
    original = {p for seg in source_segments for p in seg}
    cx, cy = (bbox[0]+bbox[2])/2.0, (bbox[1]+bbox[3])/2.0
    ux, uy = direction
    def project(p):
        x,y=p[0]-cx,p[1]-cy
        return x*ux+y*uy, -x*uy+y*ux
    rings = [backend.rings(geom) for geom in geometries]
    cut_edges = []
    for rr in rings:
        for ring in rr:
            for a,b in zip(ring,ring[1:]):
                tick()
                if a==b or _covered(a,b,source_index,strict):
                    continue
                xa,ya=project(a); xb,yb=project(b)
                if abs(ya-yb)>epsilon*2:
                    raise SplitError(tr("The cut direction error exceeds roundoff and cannot be corrected automatically."))
                cut_edges.append(((ya+yb)/2.0,a,b))
    cut_edges.sort(key=lambda item:item[0])
    groups=[]
    for entry in cut_edges:
        if not groups or entry[0]-groups[-1][0][0]>epsilon:
            groups.append([])
        groups[-1].append(entry)
    corrected={}
    max_shift=0.0
    for group in groups:
        tick()
        anchors=[project(p)[1] for _,a,b in group for p in (a,b) if p in original]
        level=math.fsum(anchors)/len(anchors) if anchors else math.fsum(x[0] for x in group)/len(group)
        for _,a,b in group:
            for p in (a,b):
                if p in original:
                    corrected[p]=p
                    continue
                nearby=[]
                for c,d in source_index.query((p[0],p[1],p[0],p[1]),epsilon):
                    dx,dy=d[0]-c[0],d[1]-c[1]
                    length=math.hypot(dx,dy)
                    fraction=((p[0]-c[0])*dx+(p[1]-c[1])*dy)/(length*length)
                    distance=abs((p[0]-c[0])*dy-(p[1]-c[1])*dx)/length
                    if distance<=epsilon and -epsilon/length<=fraction<=1+epsilon/length:
                        nearby.append((distance,c,d))
                if nearby:
                    _,c,d=min(nearby)
                    yc,yd=project(c)[1],project(d)[1]
                    if abs(yd-yc)<=epsilon:
                        # Nearly parallel original edges do not supply a stable
                        # intersection; keep the protected original endpoint.
                        candidates=[q for q in (c,d) if _distance(q,p)<=epsilon]
                        if candidates:
                            q=min(candidates,key=lambda q:_distance(q,p))
                        elif abs(project(p)[1]-level)<=epsilon:
                            dx,dy=d[0]-c[0],d[1]-c[1]
                            t=max(0.0,min(1.0,((p[0]-c[0])*dx+(p[1]-c[1])*dy)/(dx*dx+dy*dy)))
                            q=(c[0]+t*dx,c[1]+t*dy)
                        else:
                            raise SplitError(tr("A nearly parallel boundary intersection is numerically unstable."))
                    else:
                        t=(level-yc)/(yd-yc)
                        q=(c[0]+t*(d[0]-c[0]),c[1]+t*(d[1]-c[1]))
                else:
                    x,_=project(p)
                    q=(cx+x*ux-level*uy,cy+x*uy+level*ux)
                displacement=_distance(p,q)
                if displacement>epsilon*2:
                    raise SplitError(tr("Aligning the shared cut would move it beyond the numeric tolerance."))
                max_shift=max(max_shift,displacement)
                corrected[p]=q
    # Spatial hashing is an index ONLY: coordinates are never rounded to its
    # cells. Exact original source vertices always win and are never merged.
    registry=defaultdict(list)
    points=[]
    def cell(p):
        return math.floor((p[0]-cx)/epsilon),math.floor((p[1]-cy)/epsilon)
    def register(p,protect=False):
        k=cell(p)
        if not protect:
            candidates=[q for i in (-1,0,1) for j in (-1,0,1)
                        for q in registry[k[0]+i,k[1]+j] if _distance(q,p)<=epsilon]
            if candidates:
                return min(candidates,key=lambda q:(_distance(q,p),q))
        if p not in registry[k]:
            registry[k].append(p);points.append(p)
        return p
    for p in sorted(original):
        register(p,True)
    prepared=[]
    for rr in rings:
        mapped=[]
        for r in rr:
            row=[]
            for p in r:
                tick()
                q=p if p in original else register(corrected.get(p,p))
                max_shift=max(max_shift,_distance(p,q))
                if _distance(p,q)>epsilon*3:
                    raise SplitError(tr("The shared node would move beyond the numeric tolerance."))
                row.append(q)
            mapped.append(row)
        prepared.append(mapped)
    point_index=_Index([(p,p) for p in points])
    result=[]
    for geometry,rr in zip(geometries,prepared):
        rebuilt=[]
        for ring in rr:
            output=[]
            for a,b in zip(ring,ring[1:]):
                tick()
                dx,dy=b[0]-a[0],b[1]-a[1]
                length=math.hypot(dx,dy)
                if length==0:
                    continue
                vx,vy=dx/length,dy/length
                bounds=min(a[0],b[0]),min(a[1],b[1]),max(a[0],b[0]),max(a[1],b[1])
                inner=[]
                for p,_ in point_index.query(bounds,epsilon):
                    along=(p[0]-a[0])*vx+(p[1]-a[1])*vy
                    distance=abs((p[0]-a[0])*vy-(p[1]-a[1])*vx)
                    if distance<=epsilon and epsilon<along<length-epsilon:
                        inner.append((along,p))
                for p in [a]+[p for t,p in sorted(inner)]:
                    if not output or output[-1]!=p:
                        output.append(p)
            if output and output[-1]!=output[0]:
                output.append(output[0])
            if len(set(output))>=3:
                rebuilt.append(output)
        if not rebuilt:
            raise SplitError(tr("Aligning shared edges would remove a part."))
        clean=backend.from_rings(rebuilt)
        if not backend.valid(clean):
            # Only exact collapsed zero-width spikes can be removed here; the
            # independent area/coverage/direction audits still have to pass.
            # Repair shells and holes separately before subtracting holes.
            # GEOS linework makeValid on a hole sharing a collapsed edge with
            # its shell can otherwise fill that hole. Never accept that change.
            filled = []
            for ring in rebuilt:
                centered = backend.translated(backend.from_rings([ring]), -cx, -cy)
                if not backend.valid(centered):
                    centered = backend.make_valid(centered)
                filled.append(centered)
            centered = (backend.difference(filled[0], backend.union(filled[1:]))
                        if len(filled) > 1 else filled[0])
            clean = backend.translated(centered, cx, cy)
        if not backend.single(clean) or not backend.valid(clean):
            raise SplitError(tr("Aligning shared edges would change connectivity."))
        result.append(clean)
    # The local-origin makeValid round trip above can itself change an endpoint
    # by one ulp. Reuse the COMMON coordinate tuples once more, with no further
    # overlay/translation afterwards, so adjacent polygon edges are identical.
    final = []
    for geom in result:
        rr = []
        for ring in backend.rings(geom):
            row = []
            for p in ring:
                tick()
                q = p if p in original else register(p)
                if not row or row[-1] != q:
                    row.append(q)
            if row and row[-1] != row[0]:
                row.append(row[0])
            if len(set(row)) >= 3:
                rr.append(row)
        if not rr:
            raise SplitError(tr("Adding shared nodes would leave an empty polygon."))
        geom = backend.from_rings(rr)
        if not backend.valid(geom) or not backend.single(geom):
            raise SplitError(tr("Adding shared nodes would fail to produce a valid connected polygon."))
        final.append(geom)
    return final,dict(shared_nodes_conformed=True,max_node_displacement=max_shift,
                      node_displacement_limit=epsilon*3)
