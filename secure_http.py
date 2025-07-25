"""
Secure HTTP client implementation based on network-hardening-playbook.md
Implements HTTP header scrubbing and privacy-preserving measures for API requests
"""

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class SecureHTTPSession(requests.Session):
    """
    A requests Session that implements the TEE-Proxy network hardening playbook
    recommendations for privacy-preserving HTTP requests.
    """

    def __init__(self):
        super().__init__()

        # Configure retry strategy
        retry_strategy = Retry(
            total=3,
            status_forcelist=[429, 500, 502, 503, 504],
            method_whitelist=[
                "HEAD",
                "GET",
                "PUT",
                "DELETE",
                "OPTIONS",
                "TRACE",
                "POST",
            ],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.mount("http://", adapter)
        self.mount("https://", adapter)

        # Set privacy-preserving headers as per network-hardening-playbook.md
        self.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (TEEProxy)",
                "Accept-Language": "",
                "DNT": "1",
                "Sec-GPC": "1",  # Global Privacy Control
            }
        )

        # Remove tracking headers
        headers_to_remove = [
            "Cookie",
            "Referer",
            "X-Forwarded-For",
            "X-Real-IP",
            "X-Originating-IP",
            "X-Forwarded-Host",
            "X-Forwarded-Proto",
            "X-Forwarded-Server",
            "X-Forwarded-Port",
            "X-Original-URL",
            "X-Rewrite-URL",
        ]

        for header in headers_to_remove:
            self.headers.pop(header, None)

    def prepare_request(self, request):
        """Override to ensure no tracking headers are added"""
        prepared = super().prepare_request(request)

        # Remove any tracking headers that might have been added
        tracking_headers = [
            "Cookie",
            "Set-Cookie",
            "Referer",
            "X-Forwarded-For",
            "X-Real-IP",
            "X-Originating-IP",
        ]

        for header in tracking_headers:
            prepared.headers.pop(header, None)

        return prepared

    def send(self, request, **kwargs):
        """Override to ensure response headers are sanitized"""
        # Disable cookies
        kwargs["cookies"] = None

        response = super().send(request, **kwargs)

        # Remove tracking headers from response
        if hasattr(response, "headers"):
            headers_to_remove = ["Set-Cookie", "Alt-Svc", "Server", "X-Powered-By"]
            for header in headers_to_remove:
                response.headers.pop(header, None)

        return response


def create_secure_session():
    """Factory function to create a secure HTTP session"""
    return SecureHTTPSession()
