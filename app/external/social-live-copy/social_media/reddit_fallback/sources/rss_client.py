"""
Subreddit-scoped RSS fallback source.

collectors/collector.py's YARSCollector does its own primary RSS fetching
via requests+feedparser against reddit's /search.rss endpoint. This client
is now wired in as the FALLBACK source: when the primary search.rss fetch
returns zero entries for a keyword (rate-limited, no search matches, etc.),
YARSCollector.collect_keyword() calls RedditRSSClient.search() against a
fixed, keyword-mapped subreddit instead of giving up, so a single automated
run can recover data from a second path rather than requiring someone to
run this file by hand separately.
"""
import logging

import feedparser

logger = logging.getLogger(__name__)


class RedditRSSClient:

    def __init__(self):

        self.subreddits = {

            # Education
            "neet": "JEENEETards",
            "cbse": "CBSE",

            # Defence
            "drdo": "IndianDefense",
            "defence": "IndianDefense",
            "army": "IndianDefense",

            # Finance
            "finance": "IndiaInvestments",
            "stock": "IndianStreetBets",
            "market": "IndianStreetBets",
            "economy": "IndiaInvestments",

            # Technology
            "ai": "MachineLearning",
            "machine learning": "MachineLearning",
            "cybersecurity": "cybersecurity",

            # Politics
            "election": "india",
            "protest": "india",
            "government": "india",

            # Security
            "terrorism": "worldnews",
            "terror": "worldnews",

            # Disaster
            "flood": "india",
            "earthquake": "worldnews",
            "cyclone": "india",

            # Default
            "default": "india"
        }

        logger.info("RSS Client initialized")

    def _select_subreddit(self, keyword):

        keyword = keyword.lower()

        for k, subreddit in self.subreddits.items():

            if k in keyword:
                return subreddit

        return self.subreddits["default"]

    def search(self, query, limit=10):

        try:

            subreddit = self._select_subreddit(query)

            rss_url = (
                f"https://www.reddit.com/r/{subreddit}/.rss"
            )

            logger.info("RSS URL: %s", rss_url)

            feed = feedparser.parse(
                rss_url,
                request_headers={
                    "User-Agent":
                    "Mozilla/5.0 YARS RSS Collector"
                }
            )

            results = []

            if not feed.entries:

                logger.warning("No RSS entries from r/%s", subreddit)

                return results

            count = 0

            for entry in feed.entries:

                title = entry.get("title", "")
                body = entry.get("summary", "")

                combined = (
                    title + " " + body
                ).lower()

                if query.lower() not in combined:
                    continue

                results.append({

                    "id": entry.get(
                        "id",
                        entry.get("link", "")
                    ),

                    "title": title,

                    "url": entry.get(
                        "link", ""
                    ),

                    "body": body,

                    "author": entry.get(
                        "author", ""
                    ),

                    "published": entry.get(
                        "published", ""
                    ),

                    "source": f"reddit_rss_{subreddit}"
                })

                count += 1

                if count >= limit:
                    break

            logger.info("Entries Matched: %d", len(results))

            return results

        except Exception as e:

            logger.error("RSS search failed for '%s': %s", query, e)

            return []
