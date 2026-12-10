"""Severity factors: build_info(x) turns an item/event into evidence; each factor returns (scaled in [0,1], raw) so the UI can show the breakdown.
Domain registries and default (rubric) weights follow plan section 8 (sum of weights per domain = 1)."""
import re, os, json, math, sys, pathlib, functools
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import extract as X
from severity import casualty as CAS

_GEO = _ACT = None
GDP_B = {"US": 27000, "CN": 17700, "DE": 4500, "JP": 4200, "IN": 3550, "GB": 3300, "FR": 3000, "IT": 2200, "BR": 2200, "CA": 2100, "RU": 2000, "MX": 1800, "KR": 1700, "AU": 1700,
         "ES": 1580, "ID": 1370, "NL": 1120, "SA": 1070, "TR": 1100, "CH": 880, "PL": 810, "TW": 760, "SE": 590, "BE": 630, "AR": 640, "IL": 510, "TH": 500, "IE": 530, "AT": 520,
         "NO": 485, "AE": 510, "NG": 360, "EG": 390, "ZA": 380, "BD": 440, "VN": 430, "MY": 400, "SG": 500, "PH": 440, "PK": 340, "IR": 400, "CL": 340, "CO": 360, "FI": 300,
         "RO": 350, "CZ": 330, "PT": 290, "NZ": 250, "PE": 270, "IQ": 250, "KZ": 260, "UA": 160, "MM": 65, "LK": 85, "NP": 40, "AF": 20, "SY": 20, "YE": 20, "SD": 30, "ET": 160,
         "KE": 110, "GH": 76, "MA": 140, "DZ": 190, "LB": 20, "JO": 50, "KW": 160, "QA": 220, "OM": 105}
GDP_DEFAULT = 200.0


def geo():
    global _GEO
    if _GEO is None:
        from norm.geo import Geo
        _GEO = Geo()
    return _GEO


def actors():
    global _ACT
    if _ACT is None:
        from norm.actors import Actors
        _ACT = Actors(geo())
    return _ACT


@functools.lru_cache(maxsize=1)
def _country_rx():
    g = geo()
    surf = {}
    for iso, nm in g.iso_name.items():
        if len(nm) >= 4:
            surf[nm] = iso
    surf.update({"U.S.": "US", "US": "US", "America": "US", "UK": "GB", "Britain": "GB", "UAE": "AE", "Russia": "RU", "Iran": "IR", "Syria": "SY", "Turkey": "TR", "Türkiye": "TR",
                 "Vietnam": "VN", "North Korea": "KP", "South Korea": "KR", "Palestine": "PS", "Gaza": "PS", "Taiwan": "TW", "Burma": "MM"})
    from demonyms import DEMONYM
    for d, c in DEMONYM.items():
        iso = g.country.get(re.sub(r"[^a-z0-9 ]+", " ", c.lower()).strip())
        if iso and len(d) >= 5:
            surf[d.title()] = iso
    names = sorted(surf, key=len, reverse=True)
    return re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z])"), surf


def countries_in_text(text):
    rx, surf = _country_rx()
    return {surf[m.group(1)] for m in rx.finditer(text)}


@functools.lru_cache(maxsize=1)
def _g3():
    """subtopic/topic -> intensity (1..5). Reads store/teacher_g3_intensity.json (fork C) when present, else a topic-level prior."""
    prior = {"D01.T01": 2.5, "D01.T02": 2.0, "D01.T03": 3.0, "D01.T04": 2.5, "D01.T05": 2.5, "D01.T06": 3.5, "D01.T07": 4.5, "D02.T01": 1.5, "D02.T02": 1.5, "D02.T03": 2.5,
             "D02.T04": 1.5, "D03.T01": 2.0, "D03.T02": 1.5, "D03.T03": 2.5, "D03.T04": 2.0, "D04.T01": 1.5, "D04.T02": 2.5, "D04.T03": 1.5, "D04.T04": 2.0, "D04.T05": 3.5,
             "D05.T01": 1.5, "D05.T02": 2.0, "D05.T03": 3.0, "D05.T04": 3.5, "D06.T01": 3.0, "D06.T02": 2.5, "D07.T01": 1.5, "D07.T02": 3.0, "D07.T03": 2.5, "D07.T04": 3.0,
             "D08.T01": 3.5, "D08.T02": 3.5, "D09.T01": 4.0, "D09.T02": 2.5, "D09.T03": 2.5, "D09.T04": 2.5, "D09.T05": 2.0, "D00.T01": 1.0}
    out = dict(prior); src = "prior"
    p = config.STORE / "teacher_g3_intensity.json"
    if p.exists():
        try:
            d = json.loads(p.read_text())
            items = d.items() if isinstance(d, dict) else [(r.get("subtopic_id") or r.get("id"), r) for r in d]
            by_topic = {}
            for k, v in items:
                val = v.get("intensity") if isinstance(v, dict) else v
                if k and val is not None:
                    out[k] = float(val); by_topic.setdefault(".".join(k.split(".")[:2]), []).append(float(val))
            for t, vs in by_topic.items():
                out[t] = float(np.mean(vs))
            src = "g3"
        except Exception:                                   # keep the prior if the file is malformed
            pass
    return out, src


@functools.lru_cache(maxsize=1)
def _baseline():
    """per-country quantiles (0..100 step 5) of fatalities among ACLED events with >=1 death since 2018 (novelty baseline); built once, cached to store/severity_baseline.json"""
    p = config.STORE / "severity_baseline.json"
    if p.exists():
        return json.loads(p.read_text())
    import pandas as pd
    a = pd.read_parquet(config.STORE / "acled.parquet", columns=["country", "event_date", "fatalities"])
    a = a[(a.fatalities > 0) & (a.event_date >= "2018-01-01")]
    q = np.arange(0, 101, 5) / 100
    out = {"__global__": a.fatalities.quantile(q).tolist()}
    for c, g in a.groupby("country"):
        if len(g) >= 30:
            out[c] = g.fatalities.quantile(q).tolist()
    p.write_text(json.dumps(out))
    return out


def baseline_cdf(country_name, killed):
    b = _baseline(); qs = b.get(country_name) or b["__global__"]
    return float(np.searchsorted(qs, killed, side="right")) / len(qs)


def _frame(x):
    f = x.get("frame")
    if isinstance(f, str):
        try:
            f = json.loads(f)
        except Exception:
            f = None
    return f if isinstance(f, dict) else {}


def _loc_str(l):
    return l.get("name") if isinstance(l, dict) else l


def build_info(x, ref_year=None):
    """x: dict-like (headline, event_summary, text, frame, domains, entities, published_date, n_items, n_unique_sources, topic_id, subtopic_id, casualties)."""
    head = x.get("headline") or ""; summ = x.get("event_summary") or x.get("summary") or ""; text = x.get("text") or ""
    full = (head + ". " + summ + ". " + text)[:9000]
    pub = x.get("published_date")
    ref_year = ref_year or (int(str(pub)[:4]) if pub and str(pub)[:4].isdigit() else None)
    ents = x.get("entities")
    if isinstance(ents, str):
        try:
            ents = json.loads(ents)
        except Exception:
            ents = None
    lead = head + ". " + summ + ". " + text[:700]
    if os.environ.get("CAS_V1"):                                                  # old plain regex scan (kept for A/B comparison)
        cnt_all = X.merge_entities(X.counts(full, ref_year), ents)
        cnt_lead = X.merge_entities(X.counts(lead, ref_year), ents)
        casdrop = []
    else:                                                                         # context-aware: historical / cumulative / statistical / past-event numbers are dropped
        cc = CAS.item_counts(head, summ, text, pub)
        ok = lambda sp: CAS.span_ok(full, sp, pub)
        cnt_all = X.merge_entities(dict(cc["all"]), ents, validate=ok)
        cnt_lead = X.merge_entities(dict(cc["lead"]), ents, validate=ok)
        casdrop = cc["dropped"]
    cnt = {k: max(cnt_lead[k], 0.6 * cnt_all[k]) for k in cnt_all}            # numbers beyond the lead are discounted; floors use the lead only
    cas = x.get("casualties")                                   # event-level consensus casualties override when present
    if isinstance(cas, str):
        try:
            cas = json.loads(cas)
        except Exception:
            cas = None
    for k, v in (cas or {}).items():
        if k in cnt and v:
            cnt[k] = max(cnt[k], float(v))
            vl = (cas or {}).get(k + "_lead", v) if (cas or {}).get("killed_lead", "x") != "x" else v     # v2 events carry a lead-only count: hard floors use that one
            if vl:
                cnt_lead[k] = max(cnt_lead[k], float(vl))
    fr = _frame(x)
    mode, cert = X.mode_of(text, head, fr.get("mode"))
    sz = X.sizes(full)
    info = {"counts": cnt, "counts_lead": cnt_lead, "cas_dropped": casdrop, "lead": lead, "usd": X.money_usd(full), "tariff": X.tariff_pct(full), "sanction_n": X.sanction_targets(full), **sz,
            "weapon": max(X.weapon_level(lead), 0.6 * X.weapon_level(full)), "ladder": max(X.ladder_level(lead), 0.6 * X.ladder_level(full)), "mode": mode, "certainty": cert, "text": full, "head": head}
    # actors / countries / locations
    init = fr.get("initiators") or []; targ = fr.get("targets") or []
    g = geo(); A = actors()
    isos_i, isos_t, types = set(), set(), []
    for role, lst, s in (("i", init, isos_i), ("t", targ, isos_t)):
        for a in lst:
            cid, typ, iso = A.canonical(a.get("name"), _loc_str(a.get("location")))
            if iso:
                s.add(iso)
            types.append(typ)
    info["init_isos"], info["targ_isos"], info["actor_types"] = isos_i, isos_t, types
    cset = countries_in_text(full) | isos_i | isos_t
    info["countries"] = cset
    locs = [_loc_str(a.get("location")) for a in init + targ if _loc_str(a.get("location"))]
    cap = False; loc_country = None
    for l in locs:
        r = g.geocode(l)
        if r:
            loc_country = loc_country or r.get("country_name")
            if r.get("level") == "city" and r.get("country") and re.sub(r"[^a-z]", "", (r["name"] or "").lower()) == re.sub(r"[^a-z]", "", (g.iso_cap.get(r["country"], "") or "").lower()):
                cap = True
    if not loc_country and cset:
        loc_country = g.iso_name.get(sorted(cset)[0])
    info["capital"] = cap or bool(re.search(r"\b(capital|new delhi|islamabad|dhaka|kabul|kyiv|kiev|moscow|beijing|washington|tehran|jerusalem|colombo|kathmandu|naypyidaw|baghdad|damascus|riyadh|cairo|ankara)\b", full, re.I))
    info["country_name"] = loc_country
    info["chokepoint"] = bool(X.CHOKEPOINTS.search(full)); info["sea_area"] = bool(X.SEA_AREAS.search(full)); info["disputed"] = bool(X.DISPUTED.search(full))
    info["border_word"] = bool(re.search(r"\b(border|frontier|cross-border|line of control|ceasefire line)\b", full, re.I))
    # actor salience
    lead = head + ". " + summ + ". " + text[:700] + " " + " ".join(a.get("name", "") for a in init + targ)
    base = 1.0 if X.HEAD_OF_STATE.search(lead) else 0.65 if X.MINISTER.search(lead) else 0.4 if X.OFFICIAL.search(lead) else 0.2
    info["major_power"] = bool(cset & X.MAJOR_POWERS) or bool(re.search(r"\b(nato|united nations|european union|security council)\b", full, re.I))
    info["actor_salience"] = min(1.0, base + (0.2 if info["major_power"] else 0.0))
    info["armed_group"] = bool(X.ARMED_GROUPS_MAJOR.search(full)); info["armed_any"] = info["armed_group"] or ("militant_group" in types)
    info["state_vs_state"] = (1.0 if (isos_i and isos_t and not (isos_i & isos_t) and any(t in X.STATE_ROLES for t in types))
                              else 0.6 if len(cset) >= 2 and re.search(r"\b(war|military|troops|strike|attack|missile|border|clash)\b", full, re.I) else 0.0)
    killed_sent = any(X.CIVILIANS.search(s) and re.search(r"\b(killed|dead|died|attack|shot|bomb|blast|massacre|abduct|kidnap|wounded|injured)\b", s, re.I) for s in X._sentences(full))
    info["civilian_targeting"] = 1.0 if killed_sent else 0.5 if X.CIVILIANS.search(full) and info["ladder"] >= 0.55 else 0.0
    info["critical"] = X.critical_level(full)
    info["first_of_kind"] = bool(X.FIRST.search(head + " " + summ + " " + text[:600]))
    info["cross_border"] = 1.0 if (isos_i and isos_t and isos_i != isos_t) else 0.6 if re.search(r"\b(cross-border|across the border|transnational|international)\b", full, re.I) else 0.5 if len(cset) >= 2 else 0.0
    doms = x.get("domains")
    if isinstance(doms, str):
        try:
            doms = json.loads(doms)
        except Exception:
            doms = None
    info["n_domains"] = len({d.get("domain") for d in (doms or []) if d.get("domain") not in (None, "D00")}) or 1
    g3, src = _g3()
    t = x.get("topic_id") or ""
    info["intensity"] = g3.get(x.get("subtopic_id") or "", g3.get(t, 2.0)); info["intensity_src"] = src
    return info


# ------------------------------------------------------------------ scalers
def _clip(v):
    return float(max(0.0, min(1.0, v)))


def _lg(v, top):
    return _clip(math.log1p(max(v, 0.0)) / math.log1p(top))


def cas_index(i):
    c = i["counts"]
    return c["killed"] + 0.4 * c["injured"] + 0.5 * c["missing"] + 0.3 * c["kidnapped"]


# ------------------------------------------------------------------ lexicon factors per domain
_COMMOD = [(re.compile(r"\b(oil|crude|lng|natural gas|gas supply|petroleum|opec)\b", re.I), 0.9), (re.compile(r"\b(semiconductors?|chips?|rare earths?|lithium|cobalt|uranium|critical minerals?)\b", re.I), 0.9),
           (re.compile(r"\b(wheat|grain|fertili[sz]er|food (?:supply|security)|rice|edible oil)\b", re.I), 0.75), (re.compile(r"\b(steel|aluminium|aluminum|copper|coal|electric vehicles?)\b", re.I), 0.6),
           (re.compile(r"\b(pharmaceuticals?|medicines?|vaccines?)\b", re.I), 0.6)]
_SANC_BREADTH = [(re.compile(r"\b(comprehensive sanctions|full embargo|total embargo|swift|central bank|sectoral sanctions|entire sector|all imports|trade ban|oil embargo|price cap)\b", re.I), 1.0),
                 (re.compile(r"\b(sanctions?|embargo|export controls?|blacklist\w*|entity list|asset freeze|travel ban)\b", re.I), 0.45)]
_GOLD = [(re.compile(r"\b(declares? war|declaration of war|invades?|invasion)\b", re.I), 1.0),
         (re.compile(r"\b(expels?|expelled|severs?|severed (?:ties|relations)|cuts? (?:ties|diplomatic)|recalls? (?:its )?ambassador|withdraws? from (?:the )?(?:treaty|agreement|accord|talks)|ultimatum|state of emergency|martial law)\b", re.I), 0.7),
         (re.compile(r"\b(threatens?|warns? of|sanctions?|retaliat\w+|summons? (?:the )?ambassador|suspends? (?:talks|ties|treaty|relations)|boycott\w*|impeach\w*|no-confidence|coup)\b", re.I), 0.6),
         (re.compile(r"\b(condemns?|accuses?|protests? against|rejects?|criticis\w+|denounces?|demands?|calls? on)\b", re.I), 0.25),
         (re.compile(r"\b(signs?|signed|agrees?|ratif\w+|alliance|peace (?:deal|agreement)|cooperation agreement|treaty|summit|visit|talks|meets?|met with)\b", re.I), 0.18)]
_RUPTURE = re.compile(r"\b(expel\w*|sever\w*|cuts? (?:ties|diplomatic)|recall\w* (?:its )?ambassador|withdraw\w* from (?:the )?(?:treaty|agreement|accord)|suspend\w* (?:talks|ties|treaty|relations)|downgrad\w+|no-confidence|impeach\w*|coup|"
                      r"state of emergency|martial law|dissol\w+ parliament|constitutional crisis|ceasefire collapse|talks collapse|walk\w* out)\b", re.I)
_VESSEL = [(re.compile(r"\b(aircraft carrier|warships?|destroyers?|frigates?|submarines?|naval vessels?)\b", re.I), 0.9), (re.compile(r"\b(tankers?|vlcc|lng carriers?|oil tankers?|container ships?|bulk carriers?|cargo ships?|merchant (?:ships?|vessels?))\b", re.I), 0.8),
           (re.compile(r"\b(cruise|passenger ferry|ferry)\b", re.I), 0.7), (re.compile(r"\b(fishing (?:boats?|vessels?|trawlers?)|dhows?|trawlers?|boats?)\b", re.I), 0.3)]
_INCIDENT = [(re.compile(r"\b(sunk|sinking|torpedo\w*|missile (?:strike|attack)|struck by (?:a )?missile|drone attack on (?:a )?(?:ship|vessel|tanker)|mine strike|attack on (?:a )?(?:ship|vessel|tanker)|attacked (?:a )?(?:ship|vessel|tanker))\b", re.I), 1.0),
             (re.compile(r"\b(hijack\w*|seiz\w+ (?:a |the )?(?:ship|vessel|tanker)|detain\w+ (?:a |the )?(?:ship|vessel|tanker|crew)|blockade|captured (?:a |the )?(?:ship|vessel))\b", re.I), 0.8),
             (re.compile(r"\b(pirat\w+|boarded|boarding|armed robbery|robber\w+|smuggl\w+|illegal fishing|intercept\w+)\b", re.I), 0.6),
             (re.compile(r"\b(collision|collided|grounded|grounding|capsiz\w+|fire on board|oil spill|rescue)\b", re.I), 0.4),
             (re.compile(r"\b(exercises?|drills?|patrols?|port call|transit|fleet review|deploy\w+)\b", re.I), 0.25)]
_STRAT = [(re.compile(r"\b(nuclear (?:test|strike|weapon|warhead|missile)|icbm|hypersonic|ballistic missile test|thermonuclear|first strike|nuclear doctrine)\b", re.I), 1.0),
          (re.compile(r"\b(missile test|test[- ]fir\w+|launch(?:ed)? (?:a )?missiles?|mobili[sz]ation|troop build[- ]?up|forward deploy\w+|war ?games|live-fire|large-scale exercise|joint military exercise|deploys? (?:troops|forces))\b", re.I), 0.65),
          (re.compile(r"\b(exercise|drill|manoeuvres|maneuvers|deployment|patrol)\b", re.I), 0.45),
          (re.compile(r"\b(procure\w+|contract|acquisition|purchase|budget|order(?:s|ed)? (?:of )?\d*|delivery|induct\w+|commission\w+)\b", re.I), 0.3)]
_CYB = [(re.compile(r"\b(wiper|destructive attack|critical infrastructure attack|grid attack|disrupt\w+ (?:power|water|hospital|airport)|ransomware attack|crippl\w+|shut ?down (?:systems|operations|services))\b", re.I), 1.0),
        (re.compile(r"\b(data breach|breach(?:ed)?|leak\w*|exfiltrat\w+|stolen data|hack(?:ed|ers?|ing)?|ddos|defac\w+|outage|compromis\w+)\b", re.I), 0.65),
        (re.compile(r"\b(phishing|scam\w*|fraud|malware|spyware|vulnerabilit\w+|cve-\d{4}-\d+|zero-day|espionage|disinformation|influence operation)\b", re.I), 0.4)]
_SECTOR = re.compile(r"\b(hospital|health(?:care)?|energy|power grid|electric\w+|water (?:utility|supply|system)|bank\w*|financial|telecom\w*|airport|aviation|airline|railway|government|ministry|defen[cs]e|military|election\w*|port\b|logistics|pipeline|nuclear|oil|gas)\b", re.I)
_ATTR = re.compile(r"\b(state-sponsored|state-backed|nation-state|apt\d*|lazarus|fancy bear|cozy bear|sandworm|volt typhoon|salt typhoon|attributed to (?:russia|china|iran|north korea)|linked to (?:the )?(?:chinese|russian|iranian|north korean) (?:government|state|military))\b", re.I)
_HAZARD = [(re.compile(r"\b(famine|ipc (?:phase )?5|catastrophic hunger|genocide|ethnic cleansing|mass atrocit\w+)\b", re.I), 1.0),
           (re.compile(r"\b(earthquake|tsunami|cyclone|typhoon|hurricane|cholera outbreak|epidemic|pandemic|ebola|mass displacement|siege)\b", re.I), 0.8),
           (re.compile(r"\b(flood\w*|landslide|drought|wildfires?|heatwave|storm|outbreak|food insecurity|malnutrition|refugee crisis|displacement)\b", re.I), 0.6),
           (re.compile(r"\b(aid|relief|humanitarian|shelter|assistance|evacuat\w+)\b", re.I), 0.35)]
_ACCESS = re.compile(r"\b(aid (?:access|blocked|blockade|convoy (?:attacked|blocked|stopped))|block\w* (?:aid|humanitarian)|siege|besieged|cut off|obstruct\w+ (?:humanitarian|aid)|denied access|access (?:denied|restrictions?|constraints?)|crossing closed|starv\w+ )\b", re.I)
_IPC = re.compile(r"\bipc\s*(?:phase\s*)?(\d)\b|\bphase\s*(\d)\b.{0,30}\bipc\b|\b(famine)\b", re.I)
_ATTACK_T = [(re.compile(r"\b(suicide (?:bomb\w*|attack|vest)|vbied|car bomb|mass shooting|massacre|beheading|hostage[- ]taking|multiple attacks|coordinated attacks?)\b", re.I), 1.0),
             (re.compile(r"\b(ambush\w*|ied|improvised explosive|bomb\w*|blast|explosion|kidnap\w+|abduct\w+|assassinat\w+|rocket attack|drone attack|gunm[ae]n|opened fire)\b", re.I), 0.7),
             (re.compile(r"\b(attack\w*|assault\w*|arson|raid|stabb\w+|shot dead|killed)\b", re.I), 0.55),
             (re.compile(r"\b(arrest\w*|detain\w*|surrender\w*|raid(?:ed)?|busts?|seiz\w+|crackdown|neutrali[sz]ed|encounter|killed in an encounter|operation against|extort\w+|threat\w*)\b", re.I), 0.2)]
_MILIT = re.compile(r"\b(deploy\w*|reinforc\w+|build[- ]?up|mobili[sz]\w+|fortif\w+|bunkers?|fencing|troop movements?|additional troops|buildup|forward posts?)\b", re.I)
_TREATY_SUSP = re.compile(r"\b(suspend\w*|abeyance|withdr\w+|scrap\w*|terminat\w+|hold in abeyance|annul\w*|unilateral\w*)\b.{0,50}\b(treaty|accord|agreement|indus waters|ceasefire|pact)\b|\b(treaty|accord|agreement|indus waters)\b.{0,50}\b(suspended|abeyance|withdrawn|scrapped|terminated)\b", re.I)
_CLASH = [(re.compile(r"\b(killed|dead|fatalit\w+|martyred|died)\b.{0,100}\b(border|loc|line of control|frontier|crossing|post)\b|\b(border|loc|line of control|frontier)\b.{0,100}\b(killed|dead|fatalit\w+|martyred|died)\b", re.I), 1.0),
          (re.compile(r"\b(clash\w*|skirmish\w*|exchange of fire|cross-border (?:firing|shelling|fire)|artillery|shelling|face-?off|standoff|stand-off)\b", re.I), 0.75),
          (re.compile(r"\b(shots? fired|firing|opened fire|gunfire|trespass\w*|intrusion|incursion|transgress\w*|violat\w+ (?:the )?(?:airspace|ceasefire|border))\b", re.I), 0.55),
          (re.compile(r"\b(patrol|talks|meeting|flag meeting|demarcation|boundary|dispute|map|claims?)\b", re.I), 0.2)]


def _best(lst, text, default=0.0):
    b = default
    for rx, v in lst:
        if rx.search(text):
            b = max(b, v)
    return b


def _lb(lst, i):
    """lexicon rung value, lead-weighted: full value when the cue is in the lead (headline+summary+first 700 chars), 0.6x when only deeper in the text"""
    return max(_best(lst, i["lead"]), 0.6 * _best(lst, i["text"]))


def _flag(rx, i):
    return 1.0 if rx.search(i["lead"]) else 0.6 if rx.search(i["text"]) else 0.0


def _dur_lex(text):
    if re.search(r"\b(indefinite\w*|until further notice|permanent\w*|open-ended)\b", text, re.I):
        return 1.0
    if re.search(r"\b\d+\s*months?\b|\bmonths\b", text, re.I):
        return 0.7
    if re.search(r"\b\d+\s*weeks?\b|\bweeks\b", text, re.I):
        return 0.5
    if re.search(r"\b\d+\s*days?\b|\bdays\b", text, re.I):
        return 0.3
    return 0.0


def _gdp(i):
    isos = list(i["targ_isos"] or i["init_isos"] or i["countries"])[:3]
    return min([GDP_B.get(c, GDP_DEFAULT) for c in isos], default=GDP_DEFAULT)


def location_sensitivity(i):
    if i["chokepoint"]:
        return 1.0, "chokepoint"
    if i["disputed"]:
        return 0.85, "disputed zone"
    if i["capital"]:
        return 0.6, "capital"
    if i["sea_area"] or i["border_word"]:
        return 0.5, "sea area/border"
    return (0.25, "located") if i["country_name"] else (0.15, "unknown")


def novelty(i):
    lex = 0.8 if i["first_of_kind"] else 0.3
    k = i["counts"]["killed"]
    if k > 0 and i["country_name"]:
        return 0.5 * lex + 0.5 * baseline_cdf(i["country_name"], k), f"first-of-kind={i['first_of_kind']}, baseline_cdf"
    return lex, f"first-of-kind={i['first_of_kind']}"


def _usd_gdp(i):
    r = i["usd"] / (_gdp(i) * 1e9)
    return _clip(math.log10(1 + r * 1000) / 3)


def _usd_abs(i):
    return _clip((math.log10(i["usd"]) - 4) / 8) if i["usd"] > 1e4 else 0.0


def _ipc(i):
    m = _IPC.search(i.get("lead") or i["text"])
    if not m:
        return 0.0
    if m.group(3):
        return 1.0
    ph = int(m.group(1) or m.group(2))
    return {5: 1.0, 4: 0.8, 3: 0.5, 2: 0.25}.get(ph, 0.0)


# name -> fn(info) -> (scaled, raw)
F = {
    "intensity": lambda i: (_clip((i["intensity"] - 1) / 4), f"{i['intensity']:.1f} ({i['intensity_src']})"),
    "casualties": lambda i: (_lg(cas_index(i), 1000), round(cas_index(i), 1)),
    "deaths": lambda i: (_lg(i["counts"]["killed"], 10000), i["counts"]["killed"]),
    "pop_affected": lambda i: (_lg(i["counts"]["displaced"] + 0.5 * i["counts"]["affected"], 5e6), i["counts"]["displaced"] + 0.5 * i["counts"]["affected"]),
    "type_ladder": lambda i: (i["ladder"], i["ladder"]),
    "weapon_class": lambda i: (_clip(i["weapon"] / 5.0), i["weapon"]),
    "state_vs_state": lambda i: (i["state_vs_state"], i["state_vs_state"]),
    "civilian_targeting": lambda i: (i["civilian_targeting"], i["civilian_targeting"]),
    "crowd_size": lambda i: (_lg(i["crowd"], 2e5), i["crowd"]),
    "actor_salience": lambda i: (i["actor_salience"], i["actor_salience"]),
    "target_criticality": lambda i: (i["critical"], i["critical"]),
    "location_sensitivity": lambda i: location_sensitivity(i)[0:2],
    "novelty": novelty,
    "cross_border": lambda i: (i["cross_border"], i["cross_border"]),
    # D02
    "action_value": lambda i: (max(_best(_GOLD, i["lead"]), 0.6 * _best(_GOLD, i["text"][:1200])), "goldstein-style lexicon"),
    "rupture": lambda i: (_flag(_RUPTURE, i), "rupture act"),
    "n_states": lambda i: (_clip((len(i["countries"]) - 1) / 4), len(i["countries"])),
    # D03
    "usd_abs": lambda i: (_usd_abs(i), i["usd"]),
    "usd_vs_gdp": lambda i: (_usd_gdp(i), f"{i['usd']:.3g} / GDP {_gdp(i):.0f}B"),
    "sanction_breadth": lambda i: (max(_lb(_SANC_BREADTH, i), _lg(i["sanction_n"], 100)), i["sanction_n"]),
    "tariff": lambda i: (_clip(i["tariff"] / 100.0), i["tariff"]),
    "commodity_criticality": lambda i: (_lb(_COMMOD, i), "commodity lexicon"),
    "disruption_duration": lambda i: (max(_lg(i["outage_hours"], 24 * 90), _dur_lex(i["text"]) if re.search(r"\b(ban|suspend\w*|closure|closed|halt\w*|blockade|embargo|shutdown|disrupt\w*)\b", i["text"], re.I) else 0.0), i["outage_hours"]),
    # D04
    "incident_type": lambda i: (_lb(_INCIDENT, i), "IMB-style incident lexicon"),
    "vessel_type": lambda i: (_lb(_VESSEL, i), "vessel lexicon"),
    "chokepoint": lambda i: ((1.0 if X.CHOKEPOINTS.search(i["lead"]) else 0.6) if i["chokepoint"] else 0.3 if i["sea_area"] else 0.0, i["chokepoint"]),
    "navy_vs_coast_guard": lambda i: (max(_flag(re.compile(r"\b(navy|naval|warships?|destroyers?|frigates?|submarines?)\b", re.I), i), 0.6 * _flag(re.compile(r"\b(coast ?guard|maritime police|border force)\b", re.I), i), 0.1), "navy>cg>civil"),
    "shipping_disruption": lambda i: (max(_flag(re.compile(r"\b(blockade|closure of|closed the (?:strait|canal)|suspend\w* (?:transit|sailings|shipping))\b", re.I), i), 0.6 * _flag(re.compile(r"\b(insurance|war[- ]risk|rerout\w+|freight|detour|cape of good hope|diverted|shipping (?:disruption|costs))\b", re.I), i)), "shipping lexicon"),
    # D05
    "strategic_weight": lambda i: (_lb(_STRAT, i), "strategic lexicon"),
    "force_size": lambda i: (_clip(math.log10(1 + max(i["troops"], 50 * i["platforms"])) / 5), max(i["troops"], 50 * i["platforms"])),
    "contract_value": lambda i: (_usd_abs(i), i["usd"]),
    "contested_proximity": lambda i: (1.0 if i["disputed"] else 0.6 if i["border_word"] or i["chokepoint"] else 0.2, "disputed/border"),
    # D06
    "clash_ladder": lambda i: (_lb(_CLASH, i), "clash lexicon"),
    "area": lambda i: (_clip(math.log10(1 + i["area_km2"]) / 5), i["area_km2"]),
    "militarisation": lambda i: (1.0 if len(_MILIT.findall(i["text"])) >= 2 else 0.6 if _MILIT.search(i["text"]) else 0.0, "militarisation lexicon"),
    "treaty_suspension": lambda i: (_flag(_TREATY_SUSP, i), "treaty suspension"),
    # D07
    "functional_impact": lambda i: (_lb(_CYB, i), "NCISS-style impact lexicon"),
    "critical_sector": lambda i: (_clip(len(set(m.group(0).lower() for m in _SECTOR.finditer(i["text"]))) / 3), "sector lexicon"),
    "scale_records": lambda i: (_lg(i["records"], 1e8), i["records"]),
    "duration": lambda i: (_lg(i["outage_hours"], 24 * 30), i["outage_hours"]),
    "state_attribution": lambda i: (_flag(_ATTR, i), "state attribution"),
    "ransomware": lambda i: (1.0 if re.search(r"\bransomware\b", i["text"], re.I) else 0.0, "ransomware"),
    # D08
    "access_constraints": lambda i: (_flag(_ACCESS, i), "access constraint"),
    "hazard_type": lambda i: (_lb(_HAZARD, i), "hazard lexicon"),
    "ipc_phase": lambda i: (_ipc(i), "IPC"),
    # D09
    "gti_index": lambda i: (_lg(i["counts"]["killed"] * 3 + i["counts"]["injured"] * 0.5 + i["counts"]["kidnapped"] * 2 + 1, 3000), i["counts"]["killed"] * 3 + i["counts"]["injured"] * 0.5),
    "attack_type": lambda i: (_lb(_ATTACK_T, i), "attack-type lexicon"),
    "target_type": lambda i: (0.9 if re.search(r"\b(market|worshippers|mosque|church|temple|shrine|school|pilgrims|wedding|hospital)\b", i["text"], re.I) else 0.8 if X.CIVILIANS.search(i["text"]) and i["ladder"] >= 0.55 else 0.7 if X.GOVT_TGT.search(i["text"]) else 0.6 if X.SECURITY_TGT.search(i["text"]) else 0.2, "target lexicon"),
    "major_group": lambda i: (1.0 if i["armed_group"] else 0.5 if i["armed_any"] else 0.0, i["armed_group"]),
    "baseline_novelty": lambda i: ((baseline_cdf(i["country_name"], i["counts"]["killed"]) if i["counts"]["killed"] > 0 and i["country_name"] else 0.3), "ACLED country baseline CDF"),
}

DEFAULT_WEIGHTS = {
    "D01": {"intensity": .12, "casualties": .22, "type_ladder": .14, "weapon_class": .10, "state_vs_state": .08, "civilian_targeting": .08, "crowd_size": .05, "actor_salience": .06, "target_criticality": .05, "location_sensitivity": .05, "novelty": .05},
    "D02": {"action_value": .25, "actor_salience": .20, "rupture": .20, "n_states": .10, "intensity": .10, "location_sensitivity": .03, "cross_border": .04, "novelty": .08},
    "D03": {"usd_abs": .14, "usd_vs_gdp": .16, "sanction_breadth": .14, "tariff": .14, "commodity_criticality": .14, "disruption_duration": .08, "actor_salience": .06, "intensity": .06, "cross_border": .04, "novelty": .04},
    "D04": {"incident_type": .22, "vessel_type": .10, "chokepoint": .18, "navy_vs_coast_guard": .10, "shipping_disruption": .12, "casualties": .08, "weapon_class": .06, "actor_salience": .04, "intensity": .06, "novelty": .04},
    "D05": {"strategic_weight": .28, "force_size": .14, "contract_value": .10, "contested_proximity": .14, "weapon_class": .08, "actor_salience": .08, "intensity": .06, "novelty": .08, "cross_border": .04},
    "D06": {"clash_ladder": .22, "casualties": .18, "area": .08, "militarisation": .12, "treaty_suspension": .12, "location_sensitivity": .10, "actor_salience": .04, "intensity": .08, "cross_border": .06},
    "D07": {"functional_impact": .22, "critical_sector": .16, "scale_records": .16, "duration": .10, "state_attribution": .10, "ransomware": .06, "intensity": .08, "actor_salience": .04, "cross_border": .04, "novelty": .04},
    "D08": {"pop_affected": .24, "deaths": .20, "access_constraints": .12, "hazard_type": .12, "ipc_phase": .12, "intensity": .08, "location_sensitivity": .04, "novelty": .04, "cross_border": .04},
    "D09": {"gti_index": .28, "attack_type": .16, "target_type": .12, "major_group": .10, "baseline_novelty": .10, "civilian_targeting": .06, "weapon_class": .06, "intensity": .06, "location_sensitivity": .03, "actor_salience": .03},
}
assert all(abs(sum(w.values()) - 1) < 1e-9 for w in DEFAULT_WEIGHTS.values()), {d: sum(w.values()) for d, w in DEFAULT_WEIGHTS.items()}
assert all(k in F for w in DEFAULT_WEIGHTS.values() for k in w)


def factor_vector(info, domain, names=None):
    """-> {name: (scaled, raw)} for the domain's factors"""
    return {k: F[k](info) for k in (names or DEFAULT_WEIGHTS[domain])}
