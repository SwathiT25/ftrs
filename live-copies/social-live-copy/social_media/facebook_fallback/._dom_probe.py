import json
from pathlib import Path
from extractor.browser import FacebookBrowser

cfg = json.loads(Path('config.json').read_text(encoding='utf-8'))
with FacebookBrowser(cfg, headed=True) as browser:
    page = browser._context.new_page()
    meta = {}
    browser._search_from_facebook_box(page, '76 GA', cfg, meta)
    page.wait_for_timeout(5000)
    print('URL', page.url)
    print('META', meta)
    for selector in ['abbr', 'time', '[aria-label]', '[title]', '[data-tooltip-content]']:
        try:
            rows = page.locator(selector).evaluate_all("""els => els.map(e => ({
              tag:e.tagName, text:(e.innerText||'').trim().slice(0,120),
              content:(e.textContent||'').trim().slice(0,120),
              aria:e.getAttribute('aria-label'), title:e.getAttribute('title'),
              tooltip:e.getAttribute('data-tooltip-content'), datetime:e.getAttribute('datetime'),
              utime:e.getAttribute('data-utime')
            })).filter(x => x.text || x.content || x.aria || x.title || x.tooltip || x.datetime || x.utime).slice(0,80)""")
            print('SELECTOR', selector, json.dumps(rows, ensure_ascii=False))
        except Exception as exc:
            print('ERROR', selector, type(exc).__name__, exc)
    page.close()
