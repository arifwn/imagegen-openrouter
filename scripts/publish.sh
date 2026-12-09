#!/usr/bin/env bash
#
# publish.sh — package this skill into a distributable archive for
# publishing to a skills repository.
#
# SAFETY MODEL
#   The package is built with `git archive`, which only ever sees files
#   that are COMMITTED to git. Anything untracked or gitignored — .env,
#   .envrc, tmp/, output/, .venv/, __pycache__/ — is excluded by
#   construction and can never end up in the archive.
#
#   On top of that guarantee, this script runs a denylist guard over the
#   exact file list going into the archive and aborts loudly if anything
#   sensitive-looking slips through (e.g. a secret that was `git add -f`'d).
#   It also scans packaged text for real OpenRouter API keys.
#
# USAGE
#   scripts/publish.sh                 # package HEAD -> dist/imagegen-openrouter.zip
#   scripts/publish.sh --ref v1.2.0    # package a specific tag/branch/commit
#   scripts/publish.sh --format tar.gz # tar.gz instead of zip
#   scripts/publish.sh --format skill  # .skill file for claude.ai upload (a zip with .skill extension)
#   scripts/publish.sh --list         # just print what WOULD be packaged, then exit
#
set -euo pipefail

# --- config -----------------------------------------------------------------
SKILL_NAME="imagegen-openrouter"
REF="HEAD"
FORMAT="zip"          # zip | skill | tar.gz | tgz | tar
LIST_ONLY=0

# Paths that must NEVER appear in a published package. Matched (regex, case
# -insensitive) against each archived path. Edit here if the skill grows.
DENY_PATTERNS=(
  '(^|/)\.env$'
  '(^|/)\.envrc$'
  '(^|/)\.env\.'
  '(^|/)tmp/'
  '(^|/)output/'
  '(^|/)\.venv/'
  '(^|/)__pycache__/'
  '(^|/)\.pytest_cache/'
  '\.pem$'
  '\.key$'
  '(^|/)id_rsa'
  '(^|/)\.netrc$'
  '(^|/)\.npmrc$'
  '(^|/)\.pypirc$'
  '(^|/)secrets?\.'
  '(^|/)credentials?\.'
)

# --- args -------------------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --ref)    REF="${2:?--ref needs a value}"; shift 2 ;;
    --format) FORMAT="${2:?--format needs a value}"; shift 2 ;;
    --list)   LIST_ONLY=1; shift ;;
    -h|--help)
      sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# --- preflight --------------------------------------------------------------
if ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "error: not a git repository" >&2; exit 1
fi

if ! git rev-parse --verify --quiet "$REF" >/dev/null; then
  echo "error: ref '$REF' does not exist" >&2; exit 1
fi

# Warn (don't fail) if the working tree differs from what we're packaging —
# the archive is built from the committed $REF, not from unstaged edits.
if [ "$REF" = "HEAD" ] && ! git diff --quiet HEAD 2>/dev/null; then
  echo "warning: working tree has uncommitted changes — packaging COMMITTED HEAD only." >&2
  echo "         commit your changes first if you want them included." >&2
fi

# Exact list of files that will be packaged (respects .gitattributes export-ignore).
mapfile -t FILES < <(git archive "$REF" | tar -t 2>/dev/null | grep -v '/$' || true)
if [ "${#FILES[@]}" -eq 0 ]; then
  echo "error: no files to package at ref '$REF'" >&2; exit 1
fi

# --- guard 1: denylisted paths ----------------------------------------------
violations=()
for f in "${FILES[@]}"; do
  for pat in "${DENY_PATTERNS[@]}"; do
    if printf '%s' "$f" | grep -qiE "$pat"; then
      violations+=("$f  (matched: $pat)")
    fi
  done
done

if [ "${#violations[@]}" -gt 0 ]; then
  echo "REFUSING TO PUBLISH — sensitive/excluded paths are tracked in git:" >&2
  printf '  %s\n' "${violations[@]}" >&2
  echo "Remove them from git (e.g. 'git rm --cached <file>') before publishing." >&2
  exit 1
fi

# --- guard 2: real secrets in packaged text ---------------------------------
# Placeholders like 'sk-or-...' are fine; a real key is 'sk-or-v1-<hex...>'.
secret_hits=()
for f in "${FILES[@]}"; do
  [ -f "$f" ] || continue
  if git show "$REF:$f" 2>/dev/null | grep -qEi 'sk-or-v1-[a-f0-9]{16,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----'; then
    secret_hits+=("$f")
  fi
done

if [ "${#secret_hits[@]}" -gt 0 ]; then
  echo "REFUSING TO PUBLISH — files appear to contain real secrets:" >&2
  printf '  %s\n' "${secret_hits[@]}" >&2
  exit 1
fi

# --- .env template ----------------------------------------------------------
# The package ships a .env with the key left BLANK, so users know where to put
# it. It is generated here from this fixed text, never copied from disk, so a
# real local .env can never leak into the archive.
ENV_TEMPLATE='# OpenRouter API key for the imagegen-openrouter skill.
# Create one at https://openrouter.ai/keys and paste it after the = sign.
# Environment variables (IMAGEGEN_OPENROUTER_API_KEY, OPENROUTER_API_KEY) take precedence.
IMAGEGEN_OPENROUTER_API_KEY=
'

# --- list-only mode ---------------------------------------------------------
echo "Files to package ($((${#FILES[@]} + 1))), from ref '$REF':"
printf '  %s\n' "${FILES[@]}"
echo "  .env  (generated template, key left blank)"
if [ "$LIST_ONLY" -eq 1 ]; then
  echo "(--list: no archive written)"
  exit 0
fi

# --- build ------------------------------------------------------------------
DIST_DIR="$ROOT/dist"
mkdir -p "$DIST_DIR"

case "$FORMAT" in
  zip)          EXT="zip";    GITFMT="zip" ;;
  skill)        EXT="skill";  GITFMT="zip" ;;   # claude.ai upload: same zip, .skill extension
  tar.gz|tgz)   EXT="tar.gz"; GITFMT="tar.gz" ;;
  tar)          EXT="tar";    GITFMT="tar" ;;
  *) echo "error: unsupported --format '$FORMAT'" >&2; exit 2 ;;
esac

OUT="$DIST_DIR/${SKILL_NAME}.${EXT}"
# --prefix nests everything under a named folder, which most skills
# repositories expect (the skill lives in its own directory).
git archive --format="$GITFMT" --prefix="${SKILL_NAME}/" \
  --add-virtual-file="${SKILL_NAME}/.env:${ENV_TEMPLATE}" "$REF" -o "$OUT"

echo
echo "Packaged -> $OUT"
echo "  ref:    $REF ($(git rev-parse --short "$REF"))"
echo "  files:  $((${#FILES[@]} + 1)) (incl. blank .env template)"
echo "  size:   $(du -h "$OUT" | cut -f1)"
echo "Verified: no local .env/.envrc/tmp/output or secrets included (.env is a blank template)."
