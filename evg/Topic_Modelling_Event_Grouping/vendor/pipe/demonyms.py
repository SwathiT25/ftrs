"""Deterministic demonym -> country map so 'Georgian State Electrosystem' can carry location 'Georgia' without outside inference at run time."""
import re

_RAW = {
 "United States": ["us", "u.s.", "usa", "american", "americans"], "United Kingdom": ["uk", "u.k.", "british", "briton", "britain"],
 "Iran": ["iranian", "iranians"], "Iraq": ["iraqi", "iraqis"], "Israel": ["israeli", "israelis"], "Russia": ["russian", "russians"],
 "Ukraine": ["ukrainian", "ukrainians"], "China": ["chinese"], "India": ["indian", "indians"], "Pakistan": ["pakistani", "pakistanis"],
 "Afghanistan": ["afghan", "afghans"], "Bangladesh": ["bangladeshi", "bangladeshis"], "Sri Lanka": ["sri lankan"], "Nepal": ["nepali", "nepalese"],
 "Turkey": ["turkish", "turk", "türkiye"], "Syria": ["syrian", "syrians"], "Lebanon": ["lebanese"], "Saudi Arabia": ["saudi", "saudis"],
 "Egypt": ["egyptian", "egyptians"], "Ethiopia": ["ethiopian"], "Sudan": ["sudanese"], "South Sudan": ["south sudanese"], "Georgia": ["georgian", "georgians"],
 "Germany": ["german", "germans"], "France": ["french"], "Italy": ["italian", "italians"], "Spain": ["spanish"], "Poland": ["polish"],
 "Lithuania": ["lithuanian"], "Estonia": ["estonian"], "Latvia": ["latvian"], "Belarus": ["belarusian", "belarusians"], "Japan": ["japanese"],
 "Philippines": ["philippine", "filipino", "filipinos"], "Vietnam": ["vietnamese"], "Malaysia": ["malaysian", "malaysians"], "Indonesia": ["indonesian"],
 "Australia": ["australian", "australians"], "Canada": ["canadian", "canadians"], "Mexico": ["mexican", "mexicans"], "Brazil": ["brazilian"],
 "Cuba": ["cuban", "cubans"], "Venezuela": ["venezuelan"], "Nigeria": ["nigerian"], "Kenya": ["kenyan"], "South Africa": ["south african"],
 "Yemen": ["yemeni", "yemenis"], "Oman": ["omani"], "Qatar": ["qatari"], "Kuwait": ["kuwaiti"], "United Arab Emirates": ["uae", "emirati", "emiratis"],
 "Jordan": ["jordanian"], "Libya": ["libyan"], "North Korea": ["north korean"], "South Korea": ["south korean"], "Singapore": ["singaporean"],
 "Greece": ["greek"], "Netherlands": ["dutch"], "Sweden": ["swedish"], "Norway": ["norwegian"], "Denmark": ["danish"], "Finland": ["finnish"],
 "Switzerland": ["swiss"], "Austria": ["austrian"], "Belgium": ["belgian"], "Ireland": ["irish"], "Hungary": ["hungarian"], "Romania": ["romanian"],
 "Serbia": ["serbian"], "Armenia": ["armenian"], "Azerbaijan": ["azerbaijani"], "Taiwan": ["taiwanese"], "Myanmar": ["burmese", "myanmar"],
 "Thailand": ["thai"], "Cambodia": ["cambodian"], "Morocco": ["moroccan"], "Algeria": ["algerian"], "Tunisia": ["tunisian"], "Somalia": ["somali"],
 "Kazakhstan": ["kazakh"], "Uzbekistan": ["uzbek"], "Argentina": ["argentine", "argentinian"], "Colombia": ["colombian"], "Peru": ["peruvian"],
}
DEMONYM = {d: c for c, ds in _RAW.items() for d in ds}


def location_supported(loc: str, item_text: str):
    """(ok, basis). stated = location text itself is written in the item; demonym = a demonym of that country is written (e.g. 'Georgian' for 'Georgia')."""
    from validators import norm
    nt, nl = norm(item_text), norm(loc)
    if not nl:
        return False, None
    if re.search(r"(?<!\w)" + re.escape(nl) + r"(?!\w)", nt):          # whole-word match only ('Georgia' must not match 'Georgian')
        return True, "stated"
    for d, c in DEMONYM.items():
        if norm(c) == nl and re.search(r"(?<!\w)" + re.escape(d) + r"(?!\w)", nt):
            return True, "demonym"
    return False, None
