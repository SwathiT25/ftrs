from datetime import datetime, timezone


def normalize(post):

    return {
        "id": post.get("id"),
        "platform": "reddit_rss",
        "title": post.get("title"),
        "body": post.get("body"),
        "url": post.get("url"),
        "author": post.get("author"),
        "source": post.get("source"),
        "scrapedAt": datetime.now(timezone.utc).isoformat()
    }