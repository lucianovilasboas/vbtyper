#!/usr/bin/env bash
# =====================================================================
# Publica uma versão: sincroniza VERSION, roda os testes, commita, cria a
# tag anotada e empurra main + tag (o workflow gera AppImage, .deb e o
# manifesto de atualização).
#
#     ./scripts/release.sh 0.23.0 "aparelhos e atualização em um clique"
#
# Roda a partir da main, com a árvore limpa. Não faz merge de branches: o
# trabalho já tem de estar na main antes do release.
# =====================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
VERSION="${1:-}"
MESSAGE="${2:-}"

die() {
  echo "ERRO: $*" >&2
  exit 1
}

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "uso: $0 X.Y.Z [mensagem]"

cd "$ROOT"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "$BRANCH" = "main" ] || die "a release sai da main (está em $BRANCH)"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "árvore com mudanças não commitadas"

CURRENT="$(cat VERSION)"
[ "$CURRENT" != "$VERSION" ] || die "a versão atual já é $VERSION"

echo "== versão $CURRENT -> $VERSION"
"$ROOT/scripts/set-version.sh" "$VERSION"

echo "== testes do backend"
(cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest -q)

echo "== testes do desktop"
(cd desktop && uv run ruff check . && uv run ruff format --check . && uv run pytest -q)

git add VERSION backend/pyproject.toml backend/uv.lock backend/src/vb_typer/__init__.py \
  desktop/pyproject.toml desktop/uv.lock desktop/src/vb_typer_desktop/__init__.py

SUBJECT="chore(release): $VERSION"
if [ -n "$MESSAGE" ]; then
  git commit -m "$SUBJECT" -m "$MESSAGE"
else
  git commit -m "$SUBJECT"
fi

git tag -a "v$VERSION" -m "VB Typer $VERSION${MESSAGE:+: $MESSAGE}"

echo "== push da main e da tag"
git push origin main
git push origin "v$VERSION"

echo
echo "== publicado: v$VERSION"
echo "   release:  https://github.com/$(git config --get remote.origin.url | sed -E 's#.*github.com[/:]([^/]+/[^/.]+)(\.git)?#\1#')/releases/tag/v$VERSION"
echo "   workflow: https://github.com/$(git config --get remote.origin.url | sed -E 's#.*github.com[/:]([^/]+/[^/.]+)(\.git)?#\1#')/actions"
