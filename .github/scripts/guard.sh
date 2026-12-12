#!/bin/bash
# CI guard: fails when a change ADDS (or renames/copies into) a file that must
# never be in this public repo: private case folders, databases, keys and .env
# files, benchmark outputs and work folders, scraper scratch -- and any new
# picture, spreadsheet or PDF outside MEDIA_ALLOWED (below).
#
#   bash .github/scripts/guard.sh <base> [<head>]   # files added in base..head (head defaults to HEAD)
#   bash .github/scripts/guard.sh --all             # every tracked file (to check the patterns)
#
# Existing tracked files are not judged: only what a change adds. If a file
# is blocked by mistake, rename it or narrow the pattern here in the same PR
# (a reviewer then sees the change to this list).
set -euo pipefail

# Extended regexes, matched against the full path from the repo root.
BLOCKED=(
    '^example_case/'                    # private case folders (photos, reports)
    '(^|/)scraper_test/'                # scraper scratch
    '\.(db|db-wal|db-shm|db-journal|sqlite|sqlite3)$'   # databases
    '(^|/)key[^/]*\.json$'              # answer keys / service-account keys
    '(^|/)\.env[^/]*$'                  # .env, .env.local, ... (.env.example is allowed below)
    '(^|/)[^/]+\.env$'                  # hmac.env, worker.env, backup.env ...
    '(^|/)out/([^/]+/)*[^/]+\.json$'    # benchmark / run outputs
    '\.gate\.txt$'                      # benchmark gate results
    '(^|/)work-[^/]*/'                  # benchmark work folders
    '(^|/)carlink-bench/'               # the benchmark home on the server
    '(^|/)bench-[^/]*/'                 # bench-<label>/ run folders
    '(^|/)bench/(out|work|inputs|cases)/'   # bench data next to the harness
    '\.(pem|p12|pfx|htpasswd|secret)$'  # certificates, private keys, password files, ai-keys.secret
)
ALLOWED=(
    '(^|/)\.env\.example$'
)

# Pictures, spreadsheets and PDFs (system check S-L8): a customer's photo or
# a surveyor's report must never get in, whatever its folder or name, and a
# name pattern can't tell one from a harmless file. So a new one is blocked
# anywhere but the places below, which hold no customer data. Matched on the
# lower-cased path, so IMG_0001.JPG counts too. Tests draw the pictures they
# need at run time (scripts/test_gps_strip.picture); a file that really has
# to be committed gets its own line here, in the same PR, for a reviewer to
# see.
MEDIA='\.(jpe?g|jpe|jfif|png|heic|heif|avif|webp|gif|tiff?|bmp|dng|raw|mp4|mov|m4v|xlsx?|xlsm|csv|ods|pdf|docx?|odt|pptx?|zip|7z|rar)$'
MEDIA_ALLOWED=(
    # The 3D car models' textures, served to every visitor
    # (assets/vehicles/CREDIT.txt says whose): pictures directly in that
    # folder only, not a whole tree a real photo could be dropped into.
    # Test fixtures get no folder-wide pass either (fresh-eyes review M1,
    # 12 Dec 2026): tests draw what they need at run time.
    '^apps/dashboard/public/assets/vehicles/[^/]+\.(png|jpe?g|webp)$'
    # The blank templates and specs tracked today, by their exact names:
    # Resource/ as a whole would let a real surveyor's report in as a "sample".
    # ([^/]+: the space before PM is a narrow no-break one, several bytes.)
    '^Resource/1A6D70C1\.pdf$'
    '^Resource/WhatsApp Image 2026-07-26 at 4\.09\.36[^/]+PM\.jpeg$'
    '^docs/Car Incident Report Template\.pdf$'
    '^docs/Carlink Incident Reporting Dashboard [^/]+ Product Spec\.pdf$'
)

blocked_reason() {
    local path="$1" re
    for re in "${ALLOWED[@]}"; do
        [[ "$path" =~ $re ]] && return 1
    done
    for re in "${BLOCKED[@]}"; do
        if [[ "$path" =~ $re ]]; then
            printf 'path (pattern %s)' "$re"
            return 0
        fi
    done
    if [[ "${path,,}" =~ $MEDIA ]]; then
        for re in "${MEDIA_ALLOWED[@]}"; do
            [[ "$path" =~ $re ]] && return 1
        done
        printf 'file type (a picture, spreadsheet or PDF outside MEDIA_ALLOWED)'
        return 0
    fi
    return 1
}

if [ "${1:-}" = "--all" ]; then
    mapfile -d '' FILES < <(git ls-files -z)
    what="tracked file(s)"
elif [ -n "${1:-}" ]; then
    base="$1" head="${2:-HEAD}"
    mapfile -d '' FILES < <(git diff --name-only --no-renames --diff-filter=A -z "$base" "$head")
    what="file(s) added in ${base:0:12}..${head:0:12}"
else
    echo "usage: $0 <base> [<head>] | --all" >&2
    exit 2
fi

bad=0
for f in "${FILES[@]}"; do
    if reason=$(blocked_reason "$f"); then
        echo "::error file=$f::blocked $reason: $f"
        bad=$((bad + 1))
    fi
done

echo "guard: checked ${#FILES[@]} $what, $bad blocked"
if [ "$bad" -gt 0 ]; then
    echo "guard: remove these files from the change (git rm --cached <file>) and add them to .gitignore." >&2
    echo "guard: private data, keys and benchmark outputs never go into this public repo." >&2
    echo "guard: a made-up picture or file a test must have: add its exact path to MEDIA_ALLOWED in .github/scripts/guard.sh." >&2
    exit 1
fi
