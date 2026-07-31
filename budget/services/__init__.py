"""Business rules, free of any web framework.

The CLI and the web app both call into this layer, so behaviour cannot drift
between them and can be tested without an HTTP client.
"""

from . import allocation, classification, periods, suggestions

__all__ = ["allocation", "classification", "periods", "suggestions"]
