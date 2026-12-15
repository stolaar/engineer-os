# Glossary

**Artefact kind**: a type of canonical file this repository installs into hosts. There are two: a *skill* (a folder with `SKILL.md`) and a *sub-agent profile* (one Markdown file in `agents/`).

**Environment**: a named target, such as `dev`, that a data-store helper knows how to reach. Each helper lists the environment names it accepts in its `ENVIRONMENTS` table; the connection details, including database names, come from the credentials file. Agents pick one with `--env`.

**Credentials file**: the shared TOML file of secrets, grouped as `[<environment>.<store>]`, that only helpers read. Defaults to `~/.config/engineering-ai-setup/credentials.toml`. Agents never open it.

