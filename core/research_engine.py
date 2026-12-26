import datetime
import requests
import urllib.parse


class ResearchEngine:
    """Web Search and Price/News Watchlists."""

    def __init__(self):
        self.watchlists = []

    def web_search(self, query, max_results=5):
        """Perform a web search using DuckDuckGo JSON API / Instant Answer."""
        url = (
            f"https://api.duckduckgo.com/?q={urllib.parse.quote(str(query or ''))}"
            "&format=json&no_html=1&skip_disambig=1"
        )
        try:
            resp = requests.get(url, timeout=10)
            resp.raise_for_status()
            data = resp.json()

            results = []
            abstract = data.get("AbstractText", "").strip()
            if abstract:
                results.append({
                    "title": data.get("Heading", "Summary"),
                    "snippet": abstract,
                    "url": data.get("AbstractURL", ""),
                })

            related = data.get("RelatedTopics", [])
            for topic in related[:max_results]:
                if isinstance(topic, dict) and "Text" in topic:
                    results.append({
                        "title": topic.get("FirstURL", "").split("/")[-1].replace("_", " "),
                        "snippet": topic.get("Text"),
                        "url": topic.get("FirstURL", ""),
                    })

            if not results:
                html_url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(str(query or ''))}"
                results.append({
                    "title": f"DuckDuckGo Search results for '{query}'",
                    "snippet": f"Search URL: {html_url}",
                    "url": html_url,
                })

            return results
        except Exception as e:
            return [{"title": "Search Error", "snippet": f"Failed to perform search: {e}", "url": ""}]

    def add_watchlist_item(self, topic_or_url, target_price=None, notes=""):
        """Add a price, product, or news item to watchlist."""
        item = {
            "id": len(self.watchlists) + 1,
            "query": topic_or_url,
            "target_price": target_price,
            "notes": notes,
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        self.watchlists.append(item)
        return item

    def get_watchlists(self):
        return self.watchlists


# Global Singleton Instance
research = ResearchEngine()
