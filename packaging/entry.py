#!/usr/bin/python3 -I
import sys

sys.path.insert(0, "/usr/lib/linux-server")
from linux_server.cli import main

raise SystemExit(main())
