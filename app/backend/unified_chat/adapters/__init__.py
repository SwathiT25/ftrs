"""Low-level News and Social source adapters for unified chat."""

from .news import NewsAdapter

__all__ = ["NewsAdapter", "SocialAdapter"]


def __getattr__(name: str):
    if name == "SocialAdapter":
        from .social import SocialAdapter

        return SocialAdapter
    raise AttributeError(name)
