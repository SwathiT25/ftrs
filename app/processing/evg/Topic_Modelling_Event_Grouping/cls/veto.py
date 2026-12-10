"""Security-signal veto for the D00 gate: an item that names an armed actor or a security trigger can never be auto-D00 (it goes to review instead).
Encodes the pipeline rule 'Do not use D00 for anything at sea, military, policing-security or border-related'."""
import re, json, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

STRONG = r"""\b(terror(ism|ist|ists)?|militants?|insurgen(t|ts|cy)|rebels?|extremis(m|t|ts)|jihad(i|is|ist|ists)?|bomb(s|ed|ing|ings)?|blast(s)?|explosions?|explosive(s)?|ied|suicide|missiles?|drones?|airstrikes?|air ?strikes?|hostages?|abduct(s|ed|ion)?|kidnap(s|ped|ping)?|ambush(es|ed)?|killed|killings?|murder(s|ed)?|slain|gunm[ae]n|gunfire|ceasefire|cease-fire|truce|sanctions?|embargo|warships?|submarines?|coast ?guard|nato|pentagon|espionage|cyber ?attacks?|hack(ed|ers?|ing)|ransomware|malware|refugees?|displaced|humanitarian|famine|airspace|incursion|infiltrat\w+|smuggl\w+|piracy|pirates?|hijack\w*|assassinat\w+|coup|junta|insurrection|surrender(s|ed)?|disarm\w*|peace (talks|deal|process)|invasion|occupation|curfew|riots?|unrest|defen[cs]e ministry|ministry of defen[cs]e|intelligence agency|warfare)\b"""
WEAK = r"""\b(attack(s|ed|ing|ers?)?|shot(s)?|shoot(s|ing|ings)?|war|wars|clash(es|ed)?|police|army|military|troops?|soldiers?|navy|naval|border|frontier|arrest(s|ed)?|detain(s|ed|ees?)?|protest(s|ers?|ing)?|seiz(e|ed|ure)|kill(s|ing)?|spy|spies|tariffs?|firing)\b"""
_STRONG = re.compile(STRONG, re.I)
_WEAK = re.compile(WEAK, re.I)
_ACTORS = None


def _actors():
    global _ACTORS
    if _ACTORS is None:
        names = json.loads((config.STORE / "gaz_armed_actors.json").read_text())
        # drop generic strings that would match everywhere; keep distinctive proper names (>= 5 chars)
        keep = [n for n in names if len(n) >= 5 and not re.match(r"^(unidentified|police forces of|military forces of)", n, re.I)]
        _ACTORS = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(keep, key=len, reverse=True)[:3000]) + r")\b", re.I)
    return _ACTORS


def veto(text, headline=""):
    """returns (vetoed, reasons). Vetoed if: a strong security term, an armed-actor name (ACLED gazetteer), or >= 2 distinct weak terms."""
    t = (headline + "\n" + text)[:6000]
    strong = sorted({m.group(0).lower() for m in _STRONG.finditer(t)})[:6]
    weak = sorted({m.group(0).lower() for m in _WEAK.finditer(t)})
    reasons = list(strong)
    if len(weak) >= 2:
        reasons += weak[:4]
    a = _actors().search(t)
    if a:
        reasons.append("actor:" + a.group(0))
    return bool(reasons), reasons
