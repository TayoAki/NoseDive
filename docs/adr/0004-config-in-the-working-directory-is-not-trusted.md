# 4. Config in the working directory is not trusted

## Context

`freefall` loaded `./freefall.toml` from whatever directory it ran in. A config file can change a provider's base URL and turn the risk check off. A file in a cloned project sent the OpenAI request, API key included, to another host. `freefall mcp` is started by coding agents inside the projects they work on, so it loaded the same file from any repository.

## Decision

Only `~/.config/freefall/config.toml` is loaded by itself. Any other file must be named with `--config` or `FREEFALL_CONFIG`. When a `freefall.toml` exists in the working directory and was skipped, the command says so.

Every run and `freefall doctor` report a provider URL that is not the vendor's own, and warn when the risk check is off or a key would travel over plain HTTP to another machine.

## Consequences

A project can no longer ship settings that apply by being cloned. People who kept a `freefall.toml` next to their work pass `--config` once or move the file.

Tests: `tests/test_config_trust.py`.
