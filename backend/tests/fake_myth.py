#!/usr/bin/env python3
"""Stand-in for the `myth` CLI used by the tests.

Behaviour is driven by markers in the input file:
  SLEEP   -> hang (to test hard-timeout kill)
  SOLCERR -> print a Mythril-style compiler error
otherwise   -> print a text report with one issue, plus a log line on stderr
"""
import sys
import time

args = sys.argv[1:]
if args and args[0] == "version":
    print("Mythril version v0.0.0-fake")
    sys.exit(0)

assert args[0] == "analyze", args
if "-f" in args:
    path = args[args.index("-f") + 1]
else:
    path = args[1].split(":")[0]
src = open(path).read()

if "SLEEP" in src:
    time.sleep(60)
if "SOLCERR" in src:
    print(f"mythril.interfaces.cli [ERROR]: Solc experienced a fatal error.\n\n{path}:1:1: ParserError")
    sys.exit(0)

sys.stdout.write("==== Unprotected Selfdestruct ====\nSWC ID: 106\nSeverity: High\n")
sys.stdout.flush()
sys.stderr.write("mythril.laser: a log line\n")
sys.stderr.flush()
sys.stdout.write(f"--------------------\nIn file: {path}:22\n\nselfdestruct(payable(msg.sender))\n")
sys.exit(1)  # Mythril exits 1 when issues are found
