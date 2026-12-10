# Fortress crawler zone (OUR copy of the social folder only, never the live one): the live Telegram code connects
# straight to Telegram and has no proxy option, but in the crawler zone the only way out is the egress gateway.
# When FC_TELEGRAM_SOCKS=host:port is set, every TelegramClient gets the gateway SOCKS5 proxy
# (dante allows only Telegram address ranges for this lane).
import os

_p = os.environ.get("FC_TELEGRAM_SOCKS")
if _p:
    try:
        import socks
        from telethon import TelegramClient

        _host, _port = _p.rsplit(":", 1)
        _orig = TelegramClient.__init__

        def _init(self, *a, **kw):
            kw.setdefault("proxy", (socks.SOCKS5, _host, int(_port), True))
            _orig(self, *a, **kw)

        TelegramClient.__init__ = _init
    except Exception:
        pass
