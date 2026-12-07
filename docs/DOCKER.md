# Running the factory in Docker

Use this on a machine where you may run Docker but cannot install anything else, such as a customer laptop with
Docker Desktop. The image holds Claude Code, `gh`, git ≥ 2.38, Python 3.11 and the Docker CLI. The container is also
the sandbox for headless workers: they see only the two volumes below, not your laptop.

| Volume | Mounted at | Holds |
|---|---|---|
| `home` | `/home/node` | the Claude and `gh` logins, token files, ssh keys |
| `work` | `/work` | the factory checkout (`/work/agent-factory`) with `factory.toml`, tickets, notes and `.factory/` |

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
   Use HTTPS clone URLs (`https://<server>/<owner>/<repo>.git`) and give setup `--github-server <server>`.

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

## Options

- **Project toolchains.** The suites run in the container, so it needs the build tools. Install Debian packages at
  build time: `EXTRA_APT="openjdk-17-jdk-headless maven" docker compose -f docker/compose.yml build`. For anything else,
  write a Dockerfile that starts `FROM agent-factory`.
- **Corporate proxy.** Put the proxy's CA certificates (`*.crt`) in `docker/certs/` before building. Set
  `HTTPS_PROXY` under `environment` in `docker/compose.yml` when the network needs one.
- **Repos with `needs_docker = true`** (Testcontainers): uncomment the Docker socket line in `docker/compose.yml`.
  This gives the agent the host's Docker, which is as much as root on the Docker VM, so the container no longer
  sandboxes it.
- **Updating.** Rebuild the image, then in the container run `git -C /work/agent-factory pull /opt/agent-factory HEAD`.
  This needs no network access. A plain `git pull` from your remote works too.
- **Claude Code version.** The image pins nothing by default and turns the auto-updater off. Rebuild to update, or set
  the `CLAUDE_CODE_VERSION` build argument.

## Limits

- No desktop notifications: `bin/notify` cannot reach the host from the container. Important inbox items still show in
  the pane and at session start.
- On Windows, keep the work in the `work` volume, not a bind mount of a Windows folder. The babysitter's lock
  (`flock`) and git are slow or unreliable on such mounts.
