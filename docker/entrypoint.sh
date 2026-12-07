#!/usr/bin/env bash
# Every start: the CA bundle (system CAs + /proxy-certs/*.crt, also into each JDK under ~/.toolchains), the factory clone on
# first start, gh as git credential helper (HTTPS clone URLs), and the babysitter once the factory is set up.
# Then run the command (default: stay up).
set -euo pipefail

bundle=${FACTORY_CA_BUNDLE:-$HOME/.cache/factory/ca-bundle.crt}
mkdir -p "$(dirname "$bundle")"
cat /etc/ssl/certs/ca-certificates.crt > "$bundle.tmp"
shopt -s nullglob
extra=(/proxy-certs/*.crt /proxy-certs/*.pem)
for crt in "${extra[@]}"; do cat "$crt" >> "$bundle.tmp"; echo >> "$bundle.tmp"; done
mv "$bundle.tmp" "$bundle"
for keytool in "$HOME"/.toolchains/java-*/bin/keytool; do
  cacerts=$(dirname "$(dirname "$keytool")")/lib/security/cacerts
  for crt in "${extra[@]}"; do
    alias="factory-$(basename "${crt%.*}")"
    "$keytool" -list -cacerts -storepass changeit -alias "$alias" >/dev/null 2>&1 ||
      "$keytool" -importcert -noprompt -keystore "$cacerts" -storepass changeit -alias "$alias" -file "$crt" >/dev/null 2>&1 ||
      echo "entrypoint: could not add $crt to $cacerts"
  done
done
shopt -u nullglob
[ ${#extra[@]} -eq 0 ] || echo "entrypoint: trusting ${#extra[@]} extra CA certificate(s) from docker/certs"
dir=/work/agent-factory
if [ ! -d "$dir/.git" ]; then
  git clone --quiet /opt/agent-factory "$dir"
  echo "entrypoint: factory cloned into $dir"
fi
if gh auth status --hostname "${GH_HOST:-github.com}" >/dev/null 2>&1; then
  gh auth setup-git --hostname "${GH_HOST:-github.com}" >/dev/null 2>&1 || true
fi
if [ -f "$dir/factory.toml" ]; then
  (cd "$dir" && bin/factory babysitter ensure) || echo "entrypoint: babysitter did not start (see $dir/.factory/daemon.log)"
fi
exec "$@"
