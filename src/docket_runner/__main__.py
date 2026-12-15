"""`python -m docket_runner` — kurulu olmayan bir yerden de aynı CLI.

Konteynerde ya da başka bir deponun testinde `docket-runner` betiği PATH'te
olmayabilir; modül olarak çağırmak aynı `main`'i çalıştırır.
"""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
