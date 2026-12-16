#!/usr/bin/python3 -IB
import sys

sys.path.insert(0, "/usr/lib/linux-server")
from linux_server.cli import main

raise SystemExit(main())
