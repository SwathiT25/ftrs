"""Site groups for the News feed's "News Site" filter (Trusted Source pipeline).

Ported near-verbatim from the standalone Social_Monitoring project's
news_site_groups.py. The `source` column in raw.scraped_articles_trusted
holds the host an article came from, so one site shows up as many values
(chinadaily.com.cn has ~17: usa.chinadaily.com.cn, qingdao.chinadaily.com.cn,
...). A `source` value belongs to a site when it equals that domain or is a
subdomain of it, so the dropdown shows one entry per site and selecting it
filters on all of its hosts.

To add a site: append its bare domain (lowercase, no www, no scheme) to
TRUSTED_SITE_GROUPS. No other change is needed.
"""

TRUSTED_SITE_GROUPS = (
    "chinadaily.com.cn",
    "cgtn.com",
    "fmprc.gov.cn",
    "stats.gov.cn",
    "irrawaddy.com",
    "mizzima.com",
    "dvb.no",
    "bnionline.net",
    "bbc.com",
    "burmese.voanews.com",
    "rfa.org",
    "elevenmyanmar.com",
    "kachinnews.com",
    "mmbiztoday.com",
    "niice.org.np",
    "iids.org.np",
    "ndri.org.np",
    "pri.gov.np",
    "ifa.gov.np",
    "nepjol.info",
    "mod.gov.np",
    "northeastlivetv.com",
    "newslivetv.com",
    "hornbilltv.com",
    "nenow.in",
    "assamtribune.com",
    "theshillongtimes.com",
    "thesangaiexpress.com",
    "eastmojo.com",
    "nagalandpost.com",
    "ukhrultimes.com",
    "understandingwar.org",
    "thebalochistanpost.net",
    "dawn.com",
    "khaama.com",
    "sangar.info",
    "globaltimes.cn",
    "brecorder.com",
    "khyberchronicles.pk",
    "freebalochistan.com",
    "prothomalo.com",
    "dailyamardesh.com",
    "thedailystar.net",
    "dhakatribune.com",
    "bdnews24.com",
    "unglobalcompact.org",
    "bdmilitary.com",
    "afd.gov.bd",
    "turdef.com",
    "globaldefensecorp.com",
    "ispr.gov.bd",
    "defencejournalbd.com",
    "presidentsoffice.gov.lk",
    "airforce.lk",
    "erd.gov.lk",
    "mod.go.jp",
    "aspi.org.au",
    "sipri.org",
    "biiss.org",
    "idsa.in",
    "eurasiareview.com",
    "scmp.com",
    "chinamil.com.cn",
    "bd-pratidin.com",
    "banglatribune.com",
    "banglanews24.com",
    "bangladesh.un.org",
    "mrtv.gov.mm",
    "army.lk",
    "pakistanhc.lk",
    "news.navy.lk",
    "news.lk",
    "lk.china-embassy.gov.cn",
    "pmoffice.gov.lk",
    "media.gov.lk",
    "energymin.gov.lk",
    "fisheries.gov.lk",
    "mfa.gov.lk",
    "dailymirror.lk",
    "adaderana.lk",
    "dailynews.lk",
    "island.lk",
    "theguardian.com",
    "onlanka.com",
    "news.coastguard.gov.lk",
    "impriindia.com",
    "synergiafoundation.org",
    "issi.org.pk",
    "cpd.org.bd",
    "bigd.bracu.ac.bd",
    "cgs-bd.com",
    "bnpbd.org",
    "bakerinstitute.org",
    "about.iosi.global",
    "chinafile.com",
    "wassenaar.org",
    "airuniversity.af.edu",
    "cenjows.in",
    "usanasfoundation.com",
    "orfonline.org",
    "ceners-k.com",
    "bmj.bmu.edu.bd",
    "stimson.org",
    "unodc.org",
    "igad.int",
    "usni.org",
    "digital-commons.usnwc.edu",
    "wionews.com",
    "wiomsa.org",
    "presidency.gov.mv",
    "mndf.gov.mv",
    "foreign.gov.mv",
    "mv.china-embassy.gov.cn",
    "turkey-evisa.it.com",
    "mv.usembassy.gov",
    "finance.gov.mv",
    "health.gov.mv",
    "tourism.gov.mv",
    "psmnews.mv",
    "en.sun.mv",
    "edition.mv",
    "maldivesindependent.com",
    "en.thepress.mv",
    "bipss.org.bd",
    "chathamhouse.org",
    "epc.eu",
    "tillotomafoundation.org",
    "claws.co.in",
    "ndc.gov.bd",
    "dras.in",
    "icwa.in",
    "onthinktanks.org",
    "thepeninsula.org",
    "jamaat-e-islami.org",
    "vifindia.org",
)


def group_for_source(value, groups):
    """Return the site group a `source` value belongs to, or None.
    Exact match or subdomain match; if several groups match, the longest
    (most specific) wins."""
    v = (value or "").strip().lower()
    best = None
    for g in groups:
        if v == g or v.endswith("." + g):
            if best is None or len(g) > len(best):
                best = g
    return best


def like_escape(value):
    """Escape LIKE wildcards in a literal (default escape char is backslash)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
