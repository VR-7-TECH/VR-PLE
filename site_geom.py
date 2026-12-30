"""Euclidean gaps for finite planar coordinates and ordered axis-aligned boxes.

Polygons are filled simple rings in either winding, optionally closed. Touching
counts as zero distance. Visibility is blocked only by a box's open interior.
"""
from math import hypot, inf


def distance(a,b):
    x,y,u,v=a
    l,d,r,t=b
    return hypot(max(l-u,x-r,0),max(d-v,y-t,0))


def point_rect(p,r):
    x,y=p
    l,d,u,v=r
    return hypot(max(l-x,x-u,0),max(d-y,y-v,0))


def _to_segment(p,a,b):
    x,y=a
    dx,dy=b[0]-x,b[1]-y
    u,v=p[0]-x,p[1]-y
    dot=u*dx+v*dy
    if dot<=0:
        return hypot(u,v)
    if dot>=dx*dx+dy*dy:
        return hypot(p[0]-b[0],p[1]-b[1])
    return abs(u*dy-v*dx)/hypot(dx,dy)


def _intersects(a,b,r):
    # Closed slab intersection, including tangencies and point segments.
    lo,hi=0.,1.
    for i in (0,1):
        x=a[i]
        step=b[i]-x
        if step==0:
            if not r[i]<=x<=r[i+2]:
                return False
            continue
        p,q=(r[i]-x)/step,(r[i+2]-x)/step
        if p>q:
            p,q=q,p
        if p>lo:
            lo=p
        if q<hi:
            hi=q
        if lo>hi:
            return False
    return True


def segment_rect(a,b,r):
    x,y=a
    u,v=b
    # Axis-parallel segments have an exact rectangular representation.
    if x==u or y==v:
        return distance((min(x,u),min(y,v),max(x,u),max(y,v)),r)
    if _intersects(a,b,r):
        return 0.
    l,d,s,t=r
    # Disjoint edges attain minimum distance at an endpoint of at least one.
    return min(point_rect(a,r),point_rect(b,r),
               _to_segment((l,d),a,b),_to_segment((l,t),a,b),
               _to_segment((s,d),a,b),_to_segment((s,t),a,b))


def _inside(p,poly):
    x,y=p
    u,v=poly[-1]
    inside=False
    for s,t in poly:
        if (t>y)!=(v>y) and x < (u-s)*(y-t)/(v-t)+s:
            inside=not inside
        u,v=s,t
    return inside


def poly_rect(poly,r):
    if _inside((r[0],r[1]),poly):
        return 0.
    best=inf
    a=poly[-1]
    for b in poly:
        gap=segment_rect(a,b,r)
        if gap==0:
            return 0.
        if gap<best:
            best=gap
        a=b
    return best


def _cross(a,b,c):
    return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])


def _segments(a,b,c,d):
    # Strict crossings. Endpoint contact and collinear overlap are handled
    # by the four point projections, including coincident endpoints.
    u,v=_cross(a,b,c),_cross(a,b,d)
    if (u<0<v or v<0<u):
        u,v=_cross(c,d,a),_cross(c,d,b)
        if (u<0<v or v<0<u):
            return 0.
    return min(_to_segment(a,c,d),_to_segment(b,c,d),
               _to_segment(c,a,b),_to_segment(d,a,b))


def segment_poly(a,b,poly):
    if _inside(a,poly):
        return 0.
    best=inf
    c=poly[-1]
    for d in poly:
        gap=_segments(a,b,c,d)
        if gap==0:
            return 0.
        if gap<best:
            best=gap
        c=d
    return best


def blocks(a,b,r,h):
    """True iff some point of the 3D segment lies strictly inside the box."""
    if h<=0 or r[0]>=r[2] or r[1]>=r[3]:
        return False
    lo,hi=0.,1.
    for i,l,u in ((0,r[0],r[2]),(1,r[1],r[3]),(2,0,h)):
        x=a[i]
        step=b[i]-x
        if step==0:
            if not l<x<u:
                return False
            continue
        enter,leave=(l-x)/step,(u-x)/step
        if enter>leave:
            enter,leave=leave,enter
        if enter>lo:
            lo=enter
        if leave<hi:
            hi=leave
        if lo>=hi:
            return False
    return True
