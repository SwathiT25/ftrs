"""Security-signal veto for the D00 gate: an item that names an armed actor or a security trigger can never be auto-D00 (it goes to review instead).
Encodes the pipeline rule 'Do not use D00 for anything at sea, military, policing-security or border-related'."""
import re, json, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

TRIGGERS = r"""\b(attack(s|ed|ing|ers?)?|kill(s|ed|ing)?|killings?|murder(s|ed)?|slain|shot(s)?|shoot(s|ing|ings)?|gunm[ae]n|gunfire|firing|clash(es|ed)?|bomb(s|ed|ing|ings)?|blast(s)?|explosions?|explosive(s)?|ied|suicide|terror(ism|ist|ists)?|militants?|insurgen(t|ts|cy)|rebels?|extremis(m|t|ts)|jihad(i|is|ist|ists)?|arrest(s|ed)?|detain(s|ed|ees?)?|police|army|military|troops?|soldiers?|navy|naval|coast ?guard|warships?|submarines?|border|frontier|ceasefire|cease-fire|truce|sanctions?|embargo|missiles?|drones?|airstrikes?|air ?strikes?|hostages?|abduct(s|ed|ion)?|kidnap(s|ped|ping)?|ambush(es|ed)?|curfew|riots?|unrest|protest(s|ers?|ing)?|war|wars|warfare|invasion|occupation|nato|pentagon|defen[cs]e ministry|ministry of defen[cs]e|intelligence agency|espionage|spy|spies|cyber ?attacks?|hack(s|ed|ers?|ing)?|ransomware|malware|refugees?|displaced|humanitarian|famine|airspace|incursion|infiltrat\w+|smuggl\w+|piracy|pirates?|seiz(e|ed|ure)|hijack\w*|assassinat\w+|coup|junta|insurrection|surrender(s|ed)?|disarm\w*|peace (talks|deal|process)|tariffs?)\b"""
_TRIG = re.compile(TRIGGERS, re.I)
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
    """returns (vetoed: bool, reasons: list[str])"""
    t = (headline + "\n" + text)[:6000]
    reasons = sorted({m.group(0).lower() for m in _TRIG.finditer(t)})[:6]
    a = _actors().search(t)
    if a:
        reasons.append("actor:" + a.group(0))
    return bool(reasons), reasons
