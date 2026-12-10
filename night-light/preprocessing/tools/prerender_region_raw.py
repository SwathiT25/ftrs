"""Pre-render RAW DNB frames for all monitored regions (20 km radius box) x all nightly dates."""
import math, re, sys, glob, os
from multiprocessing import Pool
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "service"))
from jpss_live import raw_dnb

REGIONS = [("Yangbajain-1",29.8941,90.3768),("Yangbajain-2",29.9281,90.3184),("Yangbajain-3",29.8671,90.3703),("Yebi-1",28.8276,92.1005),("Yebi-2",28.803,92.133),("Paka",29.3325,94.4261),("Kyeo",28.4222,92.2334),("Gaocheng",29.7429,100.2815),("Diqing",27.7858,99.6583),("Dompo",29.2675,90.5627),("Pangya",29.2326,94.2241),("Dabacheng",43.5092,88.3926),("Korla-1",41.6376,86.3461),("Korla-2",41.6097,86.3537),("Jiuquan",39.6488,98.3135),("Yuquan",39.8648,98.1801),("Kangke",29.3207,94.3851),("Huangyatan",38.2758,105.9409),("Qingtongxia",37.8791,105.8568),("Golmud South",35.7467,94.3481)]
ROOT = os.path.join(os.path.dirname(__file__), "..")
DATES = sorted({re.search(r"_(\d{4})(\d{2})(\d{2})_", os.path.basename(t)).expand(r"\1-\2-\3") for t in glob.glob(ROOT + "/outputs/nightly/*/*/vnl_noaa2[01]_*_radiance.tif")})

def job(a):
    (name, lat, lon), d = a
    dl = 20 / 111.32; dn = dl / math.cos(math.radians(lat))
    try:
        raw_dnb.raw_frame((lat - dl, lon - dn, lat + dl, lon + dn), d); return name, d, "ok"
    except Exception as e:
        return name, d, f"ERR {e}"

if __name__ == "__main__":
    only = [a for a in sys.argv[1:] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a)]   # optional: only these dates (daily run)
    DATES = [d for d in DATES if not only or d in only]
    jobs = [(r, d) for d in DATES for r in REGIONS]   # date-major so each date's granule cache is reused
    with Pool(int(os.environ.get("JPSS_WORKERS", 4))) as p:
        for i, res in enumerate(p.imap_unordered(job, jobs), 1):
            print(i, len(jobs), *res, flush=True)
