# SPDX-License-Identifier: CC0-1.0
"""Generate a minimal monochrome surface-and-normal toolbar icon."""
from pathlib import Path
triangles = []
def quad(a,b,c,d):
    for tri in ((a,b,c),(a,c,d)):
        a1,b1,c1=tri
        cross=(b1[0]-a1[0])*(c1[1]-a1[1])-(b1[1]-a1[1])*(c1[0]-a1[0])
        triangles.extend(tri if cross>0 else (a1,c1,b1))
def line(a,b,width=12):
    from math import hypot
    dx,dy=b[0]-a[0],b[1]-a[1]; length=hypot(dx,dy)
    x,y=-dy*width/length/2,dx*width/length/2
    quad((a[0]+x,a[1]+y),(b[0]+x,b[1]+y),(b[0]-x,b[1]-y),(a[0]-x,a[1]-y))
# Diamond surface outline and an upright normal arrow. Y increases upward.
for a,b in zip([(29,77),(128,32),(226,77),(128,122)],[(128,32),(226,77),(128,122),(29,77)]):
    line(a,b,13)
line((128,78),(128,219),15)
line((128,219),(91,180),15)
line((128,219),(165,180),15)
coords=bytes(round(v) for point in triangles for v in point)
colors=bytes((222,222,222,255))*len(triangles)
Path(__file__).with_name('normal_align_mono_v172.dat').write_bytes(b'VCO\x00\xff\xff\x00\x00'+coords+colors)
