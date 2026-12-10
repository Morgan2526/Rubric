"""Read one user-selected public HTTPS text source for a mission."""
import http.client
import ipaddress
import socket
import ssl
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .engine import SOURCE_LIMIT


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script","style","template"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script","style","template") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def read_url(url):
    if not isinstance(url, str) or not url or len(url) > 512:
        raise ValueError("Enter a public HTTPS source URL of up to 512 characters.")
    deadline = time.monotonic() + 15
    for _ in range(4):
        dest = urlsplit(url)
        if (dest.scheme != "https" or not dest.hostname or dest.username is not None or
                dest.password is not None or dest.port not in (None,443) or len(url) > 512):
            raise ValueError("Choose a public HTTPS URL on port 443.")
        host = dest.hostname.encode("idna").decode()
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global
                                or ipaddress.ip_address(a[4][0]).is_multicast for a in addresses):
            raise ValueError("Only public Internet addresses are supported.")
        family, kind, proto, _, address = addresses[0]
        # Connect to the checked address. TLS still verifies the original hostname.
        conn = http.client.HTTPSConnection(host, timeout=8)
        try:
            with socket.socket(family,kind,proto) as raw:
                raw.settimeout(max(.1,min(8,deadline-time.monotonic())))
                raw.connect(address)
                conn.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
                conn.request("GET", (dest.path or "/") + ("?"+dest.query if dest.query else ""),
                             headers={"Accept":"text/html,text/plain,text/markdown,application/json"})
                with conn.getresponse() as response:
                    if response.status in (301,302,303,307,308) and response.getheader("Location"):
                        url = urljoin(url,response.getheader("Location"))
                        continue
                    if response.status != 200:
                        raise ValueError(f"The source returned HTTP {response.status}.")
                    kind = response.headers.get_content_type()
                    if not (kind.startswith("text/") or kind in ("application/json","application/xml")):
                        raise ValueError("Choose a text, HTML or JSON source.")
                    body = bytearray()
                    while len(body) <= 1024*1024:
                        if time.monotonic() > deadline:
                            raise ValueError("The source timed out.")
                        chunk = response.read1(32768)
                        if not chunk:
                            break
                        body.extend(chunk)
                    if len(body) > 1024*1024:
                        raise ValueError("Choose a source smaller than 1 MiB or attach a text excerpt.")
                    content = body.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                    if kind == "text/html":
                        parser = VisibleText()
                        parser.feed(content)
                        content = "\n".join(parser.parts)
                    if not 0 < len(content.strip()) <= SOURCE_LIMIT:
                        raise ValueError(f"Choose a source with 1 to {SOURCE_LIMIT:,} characters of text.")
                    return {"name":url,"text":content.strip()}
        finally:
            conn.close()
    raise ValueError("The source redirected too many times.")
