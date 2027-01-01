"""AYRA browser automation: a controlled Chrome (driver), a secure secret broker, and the browser agent loop.

Page content is untrusted DATA. Passwords never pass through the model: they only reach a password field via the
secret broker (`fill_secret`)."""
