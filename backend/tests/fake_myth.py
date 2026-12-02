#!/usr/bin/env python3
"""Stand-in for the `myth` CLI used by the tests.

Behaviour is driven by markers in the input file:
  SLEEP   -> hang (to test hard-timeout kill)
  GARBAGE -> print non-JSON and exit 1
  SOLCERR -> print Mythril-style JSON error
otherwise   -> print a JSON report with two issues
"""
import json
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
if "GARBAGE" in src:
    sys.stderr.write(f"Traceback: failed while reading {path}\n")
    print("this is not json")
    sys.exit(1)
if "SOLCERR" in src:
    print(json.dumps({"error": f"Solc experienced a fatal error in {path}", "issues": [], "success": False}))
    sys.exit(0)

report = {
    "error": None,
    "success": True,
    "issues": [
        {
            "title": "External Call To User-Supplied Address", "swc-id": "107",
            "severity": "Low", "contract": "Vault", "function": "withdraw()",
            "address": 300, "filename": path, "lineno": 15,
            "code": 'msg.sender.call{value: amount}("")',
            "description": "A call to a user-supplied address is executed.\nMake sure the callee is trusted.",
            "min_gas_used": 100, "max_gas_used": 200, "tx_sequence": {"steps": []},
        },
        {
            "title": "Unprotected Selfdestruct", "swc-id": "106",
            "severity": "High", "contract": "Vault", "function": "kill()",
            "address": 500, "filename": path, "lineno": 22,
            "code": "selfdestruct(payable(msg.sender))",
            "description": "Any sender can cause the contract to self-destruct.\nRestrict access.",
            "min_gas_used": 50, "max_gas_used": 60, "tx_sequence": {"steps": []},
        },
    ],
}
print("mythril.laser: some stray log line")  # parser must tolerate this
print(json.dumps(report))
sys.exit(1)  # Mythril may exit non-zero when issues are found
