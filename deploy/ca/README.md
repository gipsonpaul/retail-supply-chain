# Company root CA for Docker builds

Put your network's TLS-inspection root certificate in this folder as `*.crt` (PEM, public certificate only, never a private key).
The Dockerfiles install it so `pip` and `ollama pull` work behind a proxy that re-signs HTTPS traffic.

Certificate files are listed in `.gitignore` and are never committed. Each developer adds their own.
If you are not behind such a proxy, leave this folder with just this file.
