import json, urllib.request, urllib.parse
from shapely.geometry import shape, MultiLineString, mapping
from shapely.ops import linemerge
U="https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/ArcGIS/rest/services/ATS_Route/FeatureServer/0/query"
groups={}
off=0
while True:
    q={"where":"1=1","outFields":"IDENT,TYPE_CODE,LEVEL_","resultOffset":off,"resultRecordCount":2000,"f":"geojson","outSR":4326}
    with urllib.request.urlopen(U+"?"+urllib.parse.urlencode(q),timeout=120) as r: d=json.loads(r.read())
    fs=d["features"]
    for f in fs:
        p=f["properties"]; k=(p.get("IDENT"),p.get("TYPE_CODE"),p.get("LEVEL_"))
        groups.setdefault(k,[]).append(shape(f["geometry"]))
    print(off,len(fs),flush=True)
    off+=len(fs)
    if not fs or not d.get("properties",{}).get("exceededTransferLimit"): break
feats=[]
for (ident,tc,lvl),geoms in groups.items():
    lines=[]
    for g in geoms: lines+= list(g.geoms) if g.geom_type=="MultiLineString" else [g]
    m=linemerge(lines)
    m=m.simplify(0.02,preserve_topology=False)
    if m.is_empty: continue
    mm=mapping(m)
    rc=lambda c:[round(c[0],3),round(c[1],3)]
    coords=[[rc(p) for p in ln] for ln in (mm["coordinates"] if mm["type"]=="MultiLineString" else [mm["coordinates"]])]
    feats.append({"type":"Feature","geometry":{"type":"MultiLineString","coordinates":coords},"properties":{"ident":ident,"type_code":tc,"level":lvl}})
json.dump({"type":"FeatureCollection","features":feats},open("us_routes.json","w"),separators=(",",":"))
print("DONE",len(feats),flush=True)
