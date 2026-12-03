#!/usr/bin/env bash
set -euo pipefail

tag=v0.3.69
commit=f5b41d3868216aabcdb15c2b0e6669f9c1b064a6
repo=emoraos/devkit-example-led-studio
work=$(mktemp -d)
assets="$PWD/publish/assets"
notes="$PWD/publish/RELEASE.md"

test "$(git ls-remote origin "refs/tags/$tag^{}" | cut -f1)" = "$commit"
(cd "$assets" && sha256sum -c SHA256SUMS)
jq -e --arg source "$commit" --arg repo "$repo" '
  .commit == $source and .repository == $repo and .version == "0.3.69"
  and .schema == "emoraos.studio.release/1"
' "$assets/demo-release.json" >/dev/null
python3 - "$assets/demo-release.ed25519" "$work/signature.raw" <<'PY'
from pathlib import Path
import sys
value = bytes.fromhex(Path(sys.argv[1]).read_text())
assert len(value) == 64
Path(sys.argv[2]).write_bytes(value)
PY
openssl pkeyutl -verify -rawin -pubin -inkey "$assets/publisher-public-key.pem" \
    -sigfile "$work/signature.raw" -in "$assets/demo-release.json"

inspect_release() {
    gh release view "$tag" --repo "$repo" --json isDraft,body,assets,url
}

if ! inspect_release > "$work/release.json"; then
    gh release create "$tag" --repo "$repo" --verify-tag --draft \
        --title "LED Studio 0.3.69" --notes-file "$notes"
    inspect_release > "$work/release.json"
fi
jq -r .body "$work/release.json" | grep -Fx "Source commit: $commit"
jq -r .body "$work/release.json" | grep -Fx \
    "Demo manifest SHA-256: $(sha256sum "$assets/demo-release.json" | cut -d ' ' -f1)"

if [[ $(jq -r .isDraft "$work/release.json") == true ]]; then
    for path in "$assets"/*; do
        name=${path##*/}
        if ! jq -e --arg name "$name" '.assets[] | select(.name == $name)' "$work/release.json" >/dev/null; then
            gh release upload "$tag" "$path" --repo "$repo"
        fi
    done
fi
mkdir "$work/readback"
gh release download "$tag" --repo "$repo" --dir "$work/readback"
(cd "$work/readback" && sha256sum -c "$assets/SHA256SUMS")
cmp "$assets/SHA256SUMS" "$work/readback/SHA256SUMS"
if [[ $(jq -r .isDraft "$work/release.json") == true ]]; then
    gh release edit "$tag" --repo "$repo" --draft=false
fi
inspect_release | jq -e 'select(.isDraft == false) | {url, assets: [.assets[].name]}'
