# Running the factory in Docker

Use this on a machine where you may run Docker but cannot install anything else, such as a customer laptop with
Docker Desktop. The image holds Claude Code, `gh`, git ≥ 2.38, Python 3.11 and the Docker CLI. The container is also
the sandbox for headless workers: they see only the volumes below, not your laptop.

Two containers run: `factory`, and `docker`, a Docker engine of its own for tests that start containers
(Testcontainers). The test engine is privileged, but it reaches only its own containers and the `work` volume, never
the laptop's Docker or files.

| Volume | Mounted at | Holds |
|---|---|---|
| `home` | `/home/node` | the Claude and `gh` logins, token files, JDK/Node/Maven under `~/.toolchains` |
| `work` | `/work` | the factory checkout (`/work/agent-factory`) with `factory.toml`, tickets, notes and `.factory/` |
| `docker-data`, `docker-certs` | test engine | its images, and the client certificate the factory uses to reach it |

Both volumes survive rebuilds. The container restarts with Docker Desktop, and the entrypoint starts the babysitter
again once `factory.toml` exists.

## First start

1. Get this repository onto the machine. Without git, download it as a zip from the code host's web page. Only
   committed code reaches the container: the entrypoint clones the image's copy on first start.
2. From the repository root:
   ```
   docker compose -f docker/compose.yml up -d --build
   docker compose -f docker/compose.yml exec factory bash
   ```
3. In the container, log in once. Both logins are saved in the `home` volume.
   ```
   gh auth login --hostname <server> --git-protocol https   # e.g. acme.ghe.com; plain github.com when not Enterprise
   gh auth setup-git --hostname <server>                    # git then clones over HTTPS with that login
   claude                                                    # log in, then /exit
   ```
4. Start Claude in the factory with the ticket-board pane: `claude --plugin-dir mod`. On first start it runs setup.
   Use HTTPS clone URLs (`https://<server>/<owner>/<repo>.git`). Setup takes the GitHub server from `$GH_HOST` or
   the first clone URL, and installs each repo's JDK, Maven and Node (see Toolchains).

Set `GH_HOST=<server>` (in a `.env` file next to `docker/compose.yml`, or in your shell) so `gh` commands and the
entrypoint use your server by default.

## GitHub Enterprise

`server` under `[tracker]` and `[host]` in `factory.toml` names the GitHub server:

| Kind | `server` | API the factory calls |
|---|---|---|
| github.com, also Enterprise Cloud on github.com | `github.com` | `api.github.com` |
| Enterprise Cloud with data residency | `<name>.ghe.com` | `api.<name>.ghe.com` |
| Enterprise Server (self-hosted) | its host name | `<host>/api/v3`, `<host>/api/graphql` |

Your server is the host name in the address bar when you open a repository in the browser.

## Toolchains

The suites run in the container, so it needs each repo's build tools. `bin/factory toolchain <repo>` reads the repo
(Gradle and Maven Java versions, `.java-version`, `.sdkmanrc`, `.nvmrc`, `package.json` engines, `.tool-versions`),
downloads Temurin, Maven (only without `mvnw`) and Node with checksum checks into `~/.toolchains`, and writes
`~/.toolchains/<repo>.sh`. The repo's `prelude` sources that file. Setup does all of this for new repos; rerun the
command after a repo changes its Java or Node version. Other tools: the `EXTRA_APT` build argument (Debian packages),
or a Dockerfile that starts `FROM agent-factory`.

## Options

- **Corporate proxy.** Put the proxy's CA certificate (`*.crt`) in `docker/certs/` and restart:
  `docker compose -f docker/compose.yml restart`. No rebuild. Both containers trust it, and so does every JDK under
  `~/.toolchains`. Setup points here when a check fails on a certificate error. Set `HTTPS_PROXY` under `environment`
  in `docker/compose.yml` when the network needs a proxy address.
- **Updating.** Rebuild the image, then in the container run `git -C /work/agent-factory pull /opt/agent-factory HEAD`.
  This needs no network access. A plain `git pull` from your remote works too.
- **Claude Code version.** The image pins nothing by default and turns the auto-updater off. Rebuild to update, or set
  the `CLAUDE_CODE_VERSION` build argument.

## Limits

- On Windows, keep the work in the `work` volume, not a bind mount of a Windows folder. The babysitter's lock
  (`flock`) and git are slow or unreliable on such mounts.
