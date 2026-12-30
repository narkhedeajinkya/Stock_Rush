from urllib.parse import urlsplit, urlunsplit

ALTERNATE_HOSTS = {
    "www.nseindia.in": "www.nse.in",
    "nsearchives.nseindia.com": "nsearchives.nseindia.in",
}


def nse_source_urls(url: str) -> tuple[str, ...]:
    parts = urlsplit(url)
    alternate = ALTERNATE_HOSTS.get(parts.netloc)
    if parts.scheme == "https" and alternate:
        return url, urlunsplit(parts._replace(netloc=alternate))
    return (url,)
