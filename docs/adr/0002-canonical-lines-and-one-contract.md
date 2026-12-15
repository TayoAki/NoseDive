# 2. The client runs the command the gate judged

## Context

The brain parses each line the planner writes, judges it, and sends it to the Mac client. The client is written in Swift and has its own parser: it parses the line again and runs what it reads. The two parsers were kept in step by hand. They had drifted: the Swift one never split CRLF text, counted typed length differently and accepted task ids the Python one refused. Any difference is a command the safety gate never saw.

The grammar was also loose. `press enter to submit the form` pressed Return, `press cmd q` pressed Cmd alone, and a rejected line did not stop the lines after it.

## Decision

1. The grammar is exact. A line that starts with a verb and is not exactly one command is rejected, and a rejected line ends the turn. Decoration (bullets, numbering, backticks, curly quotes around text) is still forgiven.
2. The brain sends the canonical line it builds from the parsed command, never the model's spelling. The risk checker and the confirmation prompt read the same line.
3. `contract/commands.json` holds lines with what each must be: a command, rejected or prose. Both test suites run it. Change the contract first, then both parsers.

## Consequences

The client still parses text, so the contract has to be kept. Sending the parsed command as data instead would remove the second parser from the app's path; that is a larger protocol change and is not done yet.

A sloppy planner now costs a turn where it used to half-work. That is the intended trade.

Tests: `tests/test_contract.py`, `app/Tests/FreefallCoreTests/ContractTests.swift`.
