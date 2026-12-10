import json
import config
from preprocess import render_units

GUIDELINE = (config.ROOT / "guideline.md").read_text()
ENT = json.loads((config.ROOT / "entity_types.json").read_text())
_NODES = json.loads(config.TAXONOMY.read_text())["nodes"]
DOMAINS = {k: v["name"] for k, v in _NODES.items() if v["tier"] == "domain"}
TOPICS = {k: v["name"] for k, v in _NODES.items() if v["tier"] == "topic"}
PREFIX_HELP = ("ACT_=actor/organisation/person, LOC_=location, EVT_=event attribute (date, mode, method, outcome, named operation), "
               "HRM_=harm/casualties, WPN_=weapon, CYB_=cyber element, INF_=infrastructure, LEG_=treaty/law/policy, AMT_=quantity/amount, "
               "GOOD_=goods/vessels/energy, NAM_=named project/programme, NAR_=forum/narrative, STR_=strategic notice, DEF_=defence, SPC_=space")

STAGE1_SYSTEM = f"""You split a scraped web article into distinct NEWS ITEMS.

{GUIDELINE}
The article is given as numbered units [S1]..[Sn] (a unit may carry a hint tag {{separator}} or {{boilerplate?}}; hints are only hints).
Output JSON with: reasoning (<=60 words: candidate boundaries and why you kept or rejected each), items, n_news_items.
Each element of items is ONE contiguous range: item_id (1,2,... in order of appearance; a news item split into two ranges by non-news text repeats its item_id), start_unit, end_unit, kind ("news" or "non_news"), headline (<=12 words, "" for non_news), event_summary (one sentence, "" for non_news).
Ranges must cover units 1..n exactly once, in order. n_news_items = number of distinct item_ids with kind news."""

STAGE1_FEWSHOT = [
    ("""TITLE: Minister defends budget
[S1] The finance minister on Tuesday defended the new budget in parliament.
[S2] Opposition leaders called it "a betrayal of the poor," and staged a walkout.
[S3] The budget, announced last week, raises fuel taxes by 5%.
[S4] Markets fell 1% after the speech.""",
     '{"reasoning":"One event (the budget defence). Reaction, background and market effect all follow from it; no independent report.","items":[{"item_id":1,"start_unit":1,"end_unit":4,"kind":"news","headline":"Minister defends budget in parliament","event_summary":"The finance minister defended the new budget amid an opposition walkout."}],"n_news_items":1}'),
    ("""TITLE: Morning briefing
[S1] Police in Pune arrested three men on Monday for a bank robbery.
[S2] The gang had stolen 4 million rupees.
[S3] * * * {separator}
[S4] Separately, floods in Assam have displaced 20,000 people.
[S5] The state government opened 40 relief camps.
[S6] Read more on our site {boilerplate?}""",
     '{"reasoning":"S1-S2 robbery arrest; S4-S5 is an unrelated flood introduced by Separately and a separator; S6 is a link footer.","items":[{"item_id":1,"start_unit":1,"end_unit":3,"kind":"news","headline":"Three arrested for Pune bank robbery","event_summary":"Pune police arrested three men for stealing 4 million rupees from a bank."},{"item_id":2,"start_unit":4,"end_unit":5,"kind":"news","headline":"Assam floods displace 20,000","event_summary":"Floods displaced 20,000 people in Assam and the state opened 40 relief camps."},{"item_id":3,"start_unit":6,"end_unit":6,"kind":"non_news","headline":"","event_summary":""}],"n_news_items":2}'),
    ("""TITLE: Country X proposes new tariff on Country Y fish
[S1] Country X on Thursday proposed a 12% tariff on fish imports from Country Y over labour-rights concerns.
[S2] The trade office said the duty would take effect in 60 days unless Country Y reforms.
[S3] Country Y's minister called the move "unjustified" and threatened to retaliate.
[S4] The proposal follows a 2024 dispute in which Country X threatened port fees on ships built in Country Y.
[S5] Exporters in the region had earlier won exemptions from those fees.
[S6] Analysts expect shipping costs to rise.""",
     '{"reasoning":"Lead story is the tariff proposal. S4-S5 describe an earlier related dispute between the same parties as background; S3 and S6 are reaction and consequence. None is an independent report, so one item.","items":[{"item_id":1,"start_unit":1,"end_unit":6,"kind":"news","headline":"Country X proposes 12% tariff on Country Y fish","event_summary":"Country X proposed a 12% tariff on Country Y fish imports over labour concerns, drawing a retaliation threat."}],"n_news_items":1}'),
    ("""TITLE: Drone alert in border region
[S1] Authorities declared an air-danger alert on Monday after a suspected drone crossed from the neighbouring state.
[S2] Residents were told to stay indoors until the army gave the all-clear.
[S3] Authorities declared an air-danger alert on Monday after a suspected drone crossed from the neighbouring state. {duplicate of earlier unit}
[S4] Residents were told to stay indoors until the army gave the all-clear. {duplicate of earlier unit}
[S5] Related: Fuel prices rise {headline-list?}
[S6] Related: Cabinet meets Friday {headline-list?}
[S7] Related: Monsoon update {headline-list?}""",
     '{"reasoning":"S1-S2 is the only story. S3-S4 repeat S1-S2 verbatim (scrape duplication) and S5-S7 are a related-links tail, so both are non_news.","items":[{"item_id":1,"start_unit":1,"end_unit":2,"kind":"news","headline":"Air-danger alert after suspected drone crosses border","event_summary":"An air-danger alert was declared after a suspected drone crossed the border and residents were told to stay indoors."},{"item_id":2,"start_unit":3,"end_unit":7,"kind":"non_news","headline":"","event_summary":""}],"n_news_items":1}'),
]


def stage1_messages(title: str, units: list[dict]):
    msgs_user = f"TITLE: {title or '(none)'}\n{render_units(units)}"
    return STAGE1_SYSTEM, msgs_user


def stage1_fewshot_block() -> str:
    return "\n\nEXAMPLES\n" + "\n\n".join(f"Input:\n{i}\nOutput:\n{o}" for i, o in STAGE1_FEWSHOT)


SAME_EVENT_SYSTEM = """You compare two adjacent parts (A, then B) of one scraped web article. Part A contains the lead story.
Decide whether B is a SEPARATE independent news report or part of the same story.
Step 1 - shared_elements: list the actors, places or topics that B shares with A (empty list if none).
Step 2 - boundary_marker: true only if the BOUNDARY EVIDENCE given below shows B starts its own report (separator, heading, dateline or an "also/separately/meanwhile" opener).
Step 3 - decide:
 - same_event = true if B is background/history of the lead event, a reaction, quote, analysis, consequence, escalation, a comparable incident given as context, or shares actors, place or topic with A - UNLESS boundary_marker is true AND B is a self-contained report.
 - same_event = false ONLY if boundary_marker is true and B is self-contained, OR B's subject is entirely unrelated to A (no shared actors, place or topic).
Examples. A: tariff proposal on fish by X against Y; B: 2024 port-fee dispute between X and Y -> shared_elements [X, Y, trade dispute], no marker -> same_event true. A: bank robbery arrests in Pune; B: floods in Assam, preceded by a separator -> shared [], marker true -> same_event false. A: drone alert in Lithuania; B: NATO jet shot down a drone over Estonia, no marker, same drone threat -> shared [drone threat, NATO] -> same_event true.
Default to true when in doubt. Output JSON: shared_elements, boundary_marker, reasoning (<=40 words), same_event."""

def _domain_card() -> str:
    lines = []
    for d, name in DOMAINS.items():
        lines.append(f"{d} {name}")
        for t, tn in TOPICS.items():
            if t.startswith(d + "."):
                lines.append(f"   {t} {tn}")
    return "\n".join(lines)


DOMAIN_RULES = """DECISION RULES (apply to the item's MAIN subject / main setting):
- D00 = out of scope: no security, geopolitical, trade/economic-security, cyber, maritime or humanitarian relevance. Examples: school/student competitions and awards, sports, commemorations and community ceremonies (e.g. Memorial Day events), festivals, lifestyle, local business news, routine notices, domestic culture. Do not use D00 for anything at sea, military, policing-security or border-related.
- D04 = the main setting is the SEA: naval and coast-guard activity, shipping and chokepoint security (Hormuz, Red Sea, straits) INCLUDING how a crisis, ceasefire or sanctions affect shipping/insurance/freight, vessel seizures, piracy, maritime incidents and search-and-rescue, maritime exercises and drills, and maritime territorial disputes carried out by naval/coast-guard forces. Prefer D04 over D01/D03/D06 when the story is about ships, sea lanes or naval forces.
- D01 = who is threatening, coercing, repressing or fighting whom on land or in the air: explicit threats and coercive signalling (including a leader's threat of blockade), protests and unrest, repression, political violence, armed clashes between forces/states including cross-border fire, drone/air incursions. Choose D01 over D05 when the story is a conflict event, not military capability.
- D05 = military capability and posture as the subject: procurement, budgets, exercises, doctrine, deployments, force structure, defence cooperation, weapons programmes.
- D09 = terrorism, insurgency, militant groups, counter-terror policing, peace processes with armed groups.
- D06 = LAND/air borders and territory: boundary and sovereignty disputes, transboundary rivers/water treaties, border management. Not for local utilities and not for naval/maritime disputes (D04).
- D03 = economy, trade, tariffs, sanctions, energy, supply chains, infrastructure projects; bilateral agreements whose CONTENT is trade/energy/infrastructure/investment are D03 even though they are signed diplomatically; local infrastructure/utility failures (burst main, power cut) unless caused by attack (D01/D07).
- D02 = diplomacy and politics: diplomatic relations, treaties and statements, multilateral bodies, governance, elections, domestic politics, policy debates, lawsuits, rights advocacy and legal/policy disputes (including immigration and asylum policy) unless the item is about people harmed or relief delivered.
- D07 = cyber, hacking, scams, technology, space, information/hybrid warfare.
- D08 = civilian harm and relief: humanitarian crises, displacement, refugees in distress, disasters and relief delivery, deaths and abuse of civilians or detainees, access to aid.
Use the retrieved neighbours as hints about how similar articles were labelled (labels can be imperfect); the decision rules win when they conflict."""


def domain_system() -> str:
    return f"""Classify ONE news item into a primary domain and topic.
TAXONOMY (domain, then its topics):
{_domain_card()}

{DOMAIN_RULES}

Output rules: primary_domain is the ONE domain the item is mainly about (D00-D09); topic_id MUST be a topic under it (D00 uses D00.T01).
MULTI-DOMAIN: other_domains lists EVERY other domain (D01-D09 only, max 2) that the item clearly also belongs to because it has a second central subject, each with its own topic_id under that domain. Example: US sanctions on an Iranian crypto network = primary D03 (sanctions/finance), other D07 (cyber/crypto) and D01 (coercion). Add a domain ONLY if a substantial part of the item (about a quarter or more of its text) is about that subject and the item would be incomplete without it; a background paragraph, a reaction, or one sentence does NOT qualify. Leave other_domains empty for single-subject items (this is the usual case). D00 items have no other domains.
evidence_quote must be copied VERBATIM from the item (one sentence, >=12 chars).
Output JSON: reasoning (<=50 words: main subject, rule applied, any second subject), primary_domain, topic_id, other_domains ([{{domain, topic_id}}]), confidence (0-1), evidence_quote."""


DOMAIN_SYSTEM = domain_system()


def domain_user(item_text: str, neighbours=None) -> str:
    nb = ""
    if neighbours:
        nb = "SIMILAR ARTICLES ALREADY LABELLED (hints only):\n" + "\n".join(
            f"- [{n['topic']} {TOPICS.get(n['topic'], '')}] {n['title']}" for n in neighbours) + "\n\n"
    return f"{nb}NEWS ITEM:\n{item_text}"


def extraction_system(primary_domain: str, secondary: str | None):
    types = list(ENT["core"]) + list(ENT["domains"].get(primary_domain, []))
    if secondary and secondary in ENT["domains"]:
        types += [t for t in ENT["domains"][secondary] if t not in types]
    topics = {k: v for k, v in TOPICS.items() if k.startswith(primary_domain + ".")} or {"D00.T01": TOPICS.get("D00.T01", "Out of Scope")}
    sys = f"""Extract EVENTS and ENTITIES from ONE news item. Use only the text; no outside knowledge.
Be EXHAUSTIVE: capture every named person and their role, every organisation/group/force, every place (country, region, city, site), every date or time expression, every number/amount/casualty count, every weapon/vessel/system, every method or tactic, every policy/law/treaty/sanction, and every outcome stated. Prefer more complete coverage over brevity, but only what is written.
EVENTS: each distinct happening inside the item (a clash, an arrest, a statement, a sanction, a meeting...). trigger = the word/phrase exactly as written; event_type = best topic id from the list below; start_unit/end_unit = unit numbers from the item; summary = one sentence.
ENTITIES: type must be one of: {types}. {PREFIX_HELP}.
text = exact mention as written; canonical = normalised name; role = e.g. initiator, target, location, date, outcome; evidence = the exact sentence from the item containing the mention, copied verbatim WITHOUT the [S#] tag and without ellipses.
Event topics: {json.dumps(topics)}
Output JSON: events, entities."""
    return sys, set(types)


def completeness_system(types: set, base_system: str) -> str:
    return base_system + """

SECOND PASS. You will also be given entities and events already extracted. List ONLY IMPORTANT ones that are MISSING (dates and times, places, people with roles, organisations, numbers/amounts, casualties/damage, weapons/vessels, methods, laws/policies, outcomes). Do not repeat any item already listed. If nothing important is missing return empty lists."""


def completeness_user(units, start, end, done_entities, done_events) -> str:
    ent = "; ".join(f"{e['type']}:{e['text']}" for e in done_entities)[:3000]
    ev = "; ".join(e["trigger"] for e in done_events)[:800]
    return extraction_user(units, start, end) + f"\n\nALREADY EXTRACTED ENTITIES: {ent}\nALREADY EXTRACTED EVENTS: {ev}"


def extraction_user(units: list[dict], start: int, end: int) -> str:
    return "NEWS ITEM (numbered units):\n" + render_units(units[start - 1:end])


# ---------------- actor frame (plan v3) ----------------
ACTOR_FRAME_RULES = """Extract the ACTOR FRAME of ONE news item: the date, the initiator(s), the target(s), and where each actor is from. Use only what is written in the item; never use outside knowledge. Everything is optional: if something is not mentioned, leave it empty/null. When the item contains several actions, describe the MAIN EVENT given at the top of the input.

DEFINITIONS
- initiator: who performs, orders, announces or claims the MAIN action or development of the item. For a statement, the speaker/issuer is the initiator. For passive voice ("was arrested by police") the initiator is the agent (police).
- target: who or what the action is directed at or directly affects: the attacked party, the arrested or sanctioned person/entity, the party addressed, criticised, accused, sued or threatened, the country or group a policy or measure is aimed at, the victims. Most items have a target - look for it before answering empty. Leave targets empty only for a pure statement or announcement that is addressed to no one and affects no named party.
- Names: write the actor as it appears (organisation, force, group, person with title). Prefer the most specific named actor over a bare country: "US President Donald Trump" rather than "The US"; "Pakistan Army" rather than "Pakistan". Collective actors such as "protesters" or "residents" count when they are the initiator or target. One actor never appears in both lists. Lists can be empty.
- location: the country, region or city the ACTOR is FROM or BASED IN. Fill it whenever the item gives it for that actor, including when the actor's own name or title carries a place or nationality: "Pakistan Army" -> "Pakistan"; "Delhi Police" -> "Delhi"; "US President Donald Trump" -> "US"; "Georgian State Electrosystem" -> "Georgia" (a demonym maps to its country); "Lithuania's national crisis management centre" -> "Lithuania"; "The suspects, from Bihar" -> "Bihar". It is NOT where the event happened. Never use outside knowledge; if the item does not tie the actor to a place or nationality, use null.
- date: ONE date or time expression for the MAIN event, copied exactly as written and as short as possible ("Sunday", "October 25", "last week", "April 30, 2026"). Prefer an explicit calendar date or weekday ("December 22", "Tuesday") over a vague word ("today", "this morning"). Do not answer null when a date or weekday is attached to the main action or the key development. Never join several dates with "and"; pick the main event's. If the item gives none, the date field must be the JSON value null (not the word "null"). Same for location: JSON null when not stated.
- evidence: the exact sentence from the item that contains the mention, copied verbatim WITHOUT the [S#] tag.

Output JSON: reasoning (<=40 words), date ({text, evidence} or null), initiators ([{name, location, evidence}]), targets ([{name, location, evidence}])."""

ACTOR_FRAME_FEWSHOT = [
    ("""[S1] Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan's Khost province.
[S2] The Taliban government said three civilians were killed.""",
     '{"reasoning":"Army shelling: Pakistan Army initiates, Taliban positions are the target. Date Sunday. Locations stated by the actor names or text.","date":{"text":"Sunday","evidence":"Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan\'s Khost province."},"initiators":[{"name":"Pakistan Army","location":"Pakistan","evidence":"Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan\'s Khost province."}],"targets":[{"name":"Taliban","location":"Afghanistan","evidence":"Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan\'s Khost province."}]}'),
    ("""[S1] Three men were arrested by Delhi Police on October 25 for selling counterfeit notes.
[S2] The suspects, from Bihar, were produced before a court.""",
     '{"reasoning":"Passive voice: Delhi Police is the agent so the initiator; the three men are the target. Their origin Bihar is stated.","date":{"text":"October 25","evidence":"Three men were arrested by Delhi Police on October 25 for selling counterfeit notes."},"initiators":[{"name":"Delhi Police","location":"Delhi","evidence":"Three men were arrested by Delhi Police on October 25 for selling counterfeit notes."}],"targets":[{"name":"Three men","location":"Bihar","evidence":"The suspects, from Bihar, were produced before a court."}]}'),
    ("""[S1] The US Treasury on Tuesday sanctioned two crypto exchanges and a Tehran-based network leader linked to Iran's IRGC.
[S2] The exchanges are accused of laundering funds.""",
     '{"reasoning":"One sanctions action: US Treasury initiates; the exchanges and the network leader are the targets. Only the leader has a stated base (Tehran).","date":{"text":"Tuesday","evidence":"The US Treasury on Tuesday sanctioned two crypto exchanges and a Tehran-based network leader linked to Iran\'s IRGC."},"initiators":[{"name":"US Treasury","location":"US","evidence":"The US Treasury on Tuesday sanctioned two crypto exchanges and a Tehran-based network leader linked to Iran\'s IRGC."}],"targets":[{"name":"two crypto exchanges","location":null,"evidence":"The US Treasury on Tuesday sanctioned two crypto exchanges and a Tehran-based network leader linked to Iran\'s IRGC."},{"name":"network leader","location":"Tehran","evidence":"The US Treasury on Tuesday sanctioned two crypto exchanges and a Tehran-based network leader linked to Iran\'s IRGC."}]}'),
    ("""[S1] India's foreign ministry said on Friday that talks would resume next month.
[S2] No venue was announced.""",
     '{"reasoning":"A statement: the ministry is the initiator; nobody is addressed or affected, so no target.","date":{"text":"Friday","evidence":"India\'s foreign ministry said on Friday that talks would resume next month."},"initiators":[{"name":"India\'s foreign ministry","location":"India","evidence":"India\'s foreign ministry said on Friday that talks would resume next month."}],"targets":[]}'),
]


ACTOR_FRAME_FEWSHOT.append(("""[S1] Germany's defence minister Anna Weber on Thursday criticised Russian drone flights over Poland.
[S2] Georgian State Electrosystem said power was restored.""",
     '{"reasoning":"Criticism: the minister initiates, the drone flights/Russia are the target. Locations come from the actor names and the demonym.","date":{"text":"Thursday","evidence":"Germany\'s defence minister Anna Weber on Thursday criticised Russian drone flights over Poland."},"initiators":[{"name":"Germany\'s defence minister Anna Weber","location":"Germany","evidence":"Germany\'s defence minister Anna Weber on Thursday criticised Russian drone flights over Poland."}],"targets":[{"name":"Russian drone flights","location":"Russia","evidence":"Germany\'s defence minister Anna Weber on Thursday criticised Russian drone flights over Poland."}]}'))


def actor_frame_system() -> str:
    shots = "\n\n".join(f"Input:\n{i}\nOutput:\n{o}" for i, o in ACTOR_FRAME_FEWSHOT)
    return ACTOR_FRAME_RULES + "\n\nEXAMPLES\n" + shots


def actor_frame_user(units: list[dict], ranges, headline: str = "", summary: str = "") -> str:
    chosen = [u for a, b in ranges for u in units[a - 1:b]]
    main = f"MAIN EVENT of this item (defines who is initiator and target, and which date): {headline} - {summary}\n\n" if (headline or summary) else ""
    return main + "NEWS ITEM (numbered units):\n" + render_units(chosen)
