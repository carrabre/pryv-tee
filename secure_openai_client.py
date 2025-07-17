"""
Secure OpenAI client implementation that uses secure HTTP transport
based on network-hardening-playbook.md recommendations
"""

from openai import OpenAI
import httpx
from secure_http import SecureHTTPSession


class SecureHTTPXClient(httpx.Client):
    """
    HTTPX client wrapper that implements secure headers based on our playbook
    """
    
    def __init__(self, *args, **kwargs):
        # Set secure default headers
        default_headers = {
            'User-Agent': 'Mozilla/5.0 (TEEProxy)',
            'Accept-Language': '',
            'DNT': '1',
            'Sec-GPC': '1'
        }
        
        if 'headers' in kwargs:
            kwargs['headers'].update(default_headers)
        else:
            kwargs['headers'] = default_headers
            
        # Disable cookies
        kwargs['cookies'] = None
        
        super().__init__(*args, **kwargs)
    
    def _merge_headers(self, headers):
        """Override to ensure no tracking headers are added"""
        merged = super()._merge_headers(headers)
        
        # Remove any tracking headers
        tracking_headers = [
            'cookie', 'set-cookie', 'referer', 'x-forwarded-for',
            'x-real-ip', 'x-originating-ip'
        ]
        
        for header in tracking_headers:
            merged.pop(header, None)
            
        return merged


def create_secure_openai_client(api_key: str, base_url: str = None):
    """
    Create a secure OpenAI client with privacy-preserving HTTP transport
    
    Args:
        api_key: OpenAI API key
        base_url: Optional base URL for API (e.g., for x.ai)
    
    Returns:
        OpenAI client configured with secure HTTP transport
    """
    # Create secure HTTPX client
    http_client = SecureHTTPXClient(
        timeout=30.0,
        verify=True,  # Always verify SSL certificates
        follow_redirects=False  # Don't follow redirects automatically
    )
    
    # Create OpenAI client with secure HTTP client
    client_kwargs = {
        'api_key': api_key,
        'http_client': http_client
    }
    
    if base_url:
        client_kwargs['base_url'] = base_url
    
    return OpenAI(**client_kwargs) 