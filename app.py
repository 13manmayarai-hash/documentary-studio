"""Entry point of the hosted site. For local use without a server, see README.md."""
from web.site import app

if __name__ == "__main__":
    app.run(port=8000)
