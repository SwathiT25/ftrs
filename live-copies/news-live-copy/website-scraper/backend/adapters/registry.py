"""
backend/adapters/registry.py

Maps a domain to a SiteAdapter instance. Reads every config/site_adapters/*.json
file (one JSON file per site group, so the three Phase 3 conversion agents can
each own their own file without merge conflicts -- see plan.md Phase 3) and
merges them into one domain -> spec table, re-read from disk on every call so
editing a spec file takes effect without restarting the app.

Entry shape (one object per domain) inside any config/site_adapters/*.json's
top-level list:
    {"domain": "eastmojo.com", "adapter": "wordpress"}
    {"domain": "prothomalo.com", "adapter": "quintype"}
    {"domain": "chinadaily.com.cn", "adapter": "feed"}
    {"domain": "sipri.org", "adapter": "declarative", "spec": {...}}
    {"domain": "dawn.com", "adapter": "bespoke", "module": "backend.adapters.sites.dawn_com", "class": "DawnAdapter"}

`domain` should be the bare registrable domain (no "www.", no scheme) --
matched via backend.url_classifier.bare_domain() so "https://www.dawn.com/"
and "dawn.com" resolve to the same entry.
"""
import importlib
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from backend.adapters.base import SiteAdapter
from backend.adapters.platforms.declarative import DeclarativeAdapter
from backend.adapters.platforms.feed import FeedAdapter
from backend.adapters.platforms.quintype import QuintypeAdapter
from backend.adapters.platforms.wordpress import WordPressAdapter

_CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config" / "site_adapters"
_URLS_JSON_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "urls.json"

_BUILTIN_ADAPTERS = {
    "wordpress": WordPressAdapter,
    "quintype": QuintypeAdapter,
    "feed": FeedAdapter,
}


def _load_all_specs_with_source() -> Dict[str, Tuple[Dict[str, Any], Path]]:
    specs: Dict[str, Tuple[Dict[str, Any], Path]] = {}
    if _CONFIG_DIR.is_dir():
        for path in sorted(_CONFIG_DIR.glob("*.json")):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    entries = json.load(fh)
            except Exception as exc:
                print(f"[AdapterRegistry] Failed to parse {path}: {exc}")
                continue
            if not isinstance(entries, list):
                continue
            for entry in entries:
                domain = (entry.get("domain") or "").strip().lower()
                if domain.startswith("www."):
                    domain = domain[4:]
                if domain:
                    specs[domain] = (entry, path)

    # Dynamically merge verified adapter & feed_url hints/overrides from config/urls.json
    if _URLS_JSON_PATH.is_file():
        try:
            with open(_URLS_JSON_PATH, "r", encoding="utf-8") as ufh:
                udata = json.load(ufh)
            from backend.url_classifier import bare_domain
            for uentry in udata.get("urls", []):
                dom = bare_domain(uentry.get("url") or "")
                if not dom:
                    continue
                u_adapter = (uentry.get("adapter") or "").strip().lower()
                u_feed = uentry.get("feed_url")
                u_feeds = uentry.get("feed_urls") or ([u_feed] if u_feed else [])
                override = bool(uentry.get("adapter_override"))

                if dom in specs:
                    existing_spec, existing_path = specs[dom]
                    if override and u_adapter == "generic":
                        specs.pop(dom, None)
                    elif override and u_adapter in _BUILTIN_ADAPTERS:
                        new_spec = {"domain": dom, "adapter": u_adapter}
                        if u_adapter == "feed" and u_feeds:
                            new_spec["feed_urls"] = u_feeds
                        specs[dom] = (new_spec, _URLS_JSON_PATH)
                    elif existing_spec.get("adapter") == "feed" and u_feeds and (override or not existing_spec.get("feed_urls")):
                        updated_spec = dict(existing_spec)
                        updated_spec["feed_urls"] = u_feeds
                        specs[dom] = (updated_spec, _URLS_JSON_PATH)
                elif u_adapter in _BUILTIN_ADAPTERS:
                    if u_adapter != "feed" or u_feeds:
                        new_spec = {"domain": dom, "adapter": u_adapter}
                        if u_feeds:
                            new_spec["feed_urls"] = u_feeds
                        specs[dom] = (new_spec, _URLS_JSON_PATH)

                # Optional per-site throttle knobs (see FeedAdapter.__init__).
                _tune = {k: uentry[k] for k in ("fetch_workers", "request_delay_seconds") if uentry.get(k) is not None}
                if _tune and dom in specs:
                    _sp, _pp = specs[dom]
                    specs[dom] = ({**_sp, **_tune}, _pp)
        except Exception as exc:
            print(f"[AdapterRegistry] Failed reading urls.json overrides: {exc}")

    return specs


def _load_all_specs() -> Dict[str, Dict[str, Any]]:
    specs_with_source = _load_all_specs_with_source()
    return {k: v[0] for k, v in specs_with_source.items()}


def get_adapter_info_for_domain(domain: str) -> Dict[str, Any]:
    """
    Returns full metadata for the registered adapter of this domain:
    - has_adapter: bool
    - adapter_type: str (e.g. 'wordpress', 'feed', 'quintype', 'declarative', 'bespoke', or 'generic')
    - adapter_class: str
    - config_file: str (e.g. 'batch_h_36_candidates.json') or None
    - is_valid: bool
    - error: Optional[str]
    - spec: Optional[Dict[str, Any]]
    """
    domain = (domain or "").strip().lower()
    if domain.startswith("www."):
        domain = domain[4:]

    specs_map = _load_all_specs_with_source()
    if domain not in specs_map:
        return {
            "has_adapter": False,
            "adapter_type": "generic",
            "adapter_class": "GenericPipelineAdapter",
            "config_file": None,
            "is_valid": True,
            "error": None,
            "spec": None,
        }

    entry, config_path = specs_map[domain]
    kind = entry.get("adapter", "generic")
    config_filename = config_path.name
    class_name = None
    is_valid = True
    error_msg = None

    if kind == "feed":
        class_name = "FeedAdapter"
        if not entry.get("feed_urls"):
            is_valid = False
            error_msg = "Feed adapter entry missing feed_urls"
    elif kind in _BUILTIN_ADAPTERS:
        class_name = _BUILTIN_ADAPTERS[kind].__name__
    elif kind == "declarative":
        class_name = "DeclarativeAdapter"
        spec = entry.get("spec")
        if not spec or "listing_url_template" not in spec or "article_link_selector" not in spec:
            is_valid = False
            error_msg = "Declarative entry missing required spec fields"
    elif kind == "bespoke":
        module_path = entry.get("module")
        class_name = entry.get("class")
        if not module_path or not class_name:
            is_valid = False
            error_msg = "Bespoke entry missing module or class name"
        else:
            try:
                mod = importlib.import_module(module_path)
                getattr(mod, class_name)
            except Exception as e:
                is_valid = False
                error_msg = f"Failed to import bespoke adapter: {e}"
    else:
        class_name = "Unknown"
        is_valid = False
        error_msg = f"Unknown adapter kind '{kind}'"

    return {
        "has_adapter": True,
        "adapter_type": kind,
        "adapter_class": class_name,
        "config_file": config_filename,
        "is_valid": is_valid,
        "error": error_msg,
        "spec": entry,
    }



def get_adapter_for_domain(domain: str) -> Optional[SiteAdapter]:
    """Returns a fresh adapter instance for this domain, or None if no
    adapter is registered (caller should fall back to the generic pipeline).
    A fresh instance every call -- adapters keep per-call cursor state on
    `self`, so a cached singleton would leak state across concurrent jobs."""
    domain = (domain or "").strip().lower()
    if domain.startswith("www."):
        domain = domain[4:]

    specs = _load_all_specs()
    entry = specs.get(domain)
    if not entry:
        return None

    kind = entry.get("adapter")
    if kind == "feed":
        return FeedAdapter(
            feed_urls=entry.get("feed_urls"),
            fetch_workers=entry.get("fetch_workers"),
            request_delay_seconds=entry.get("request_delay_seconds"),
        )
    if kind in _BUILTIN_ADAPTERS:
        return _BUILTIN_ADAPTERS[kind]()

    if kind == "declarative":
        spec = entry.get("spec")
        if not spec or "listing_url_template" not in spec or "article_link_selector" not in spec:
            print(f"[AdapterRegistry] {domain}: declarative entry missing required spec fields")
            return None
        return DeclarativeAdapter(spec)

    if kind == "bespoke":
        module_path = entry.get("module")
        class_name = entry.get("class")
        if not module_path or not class_name:
            print(f"[AdapterRegistry] {domain}: bespoke entry missing module/class")
            return None
        try:
            module = importlib.import_module(module_path)
            adapter_cls = getattr(module, class_name)
            return adapter_cls()
        except Exception as exc:
            print(f"[AdapterRegistry] {domain}: failed to load bespoke adapter {module_path}.{class_name}: {exc}")
            return None

    print(f"[AdapterRegistry] {domain}: unknown adapter kind '{kind}'")
    return None


def has_adapter_config(domain: str) -> bool:
    domain = (domain or "").strip().lower()
    if domain.startswith("www."):
        domain = domain[4:]
    return domain in _load_all_specs()
