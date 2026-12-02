#!/usr/bin/env bash
#
# Glass Database — quick install on an existing Ubuntu server.
#
#   sudo bash deploy/install.sh [domain] [--webserver apache|nginx|none]
#
# Run from inside the project directory (the folder with central/, api/,
# admin/, deploy/). Default domain: glassdatabase.org.
#
# The APP TIER (service user, venv, DB, systemd services) is identical no
# matter what fronts it. Only the reverse-proxy layer differs:
#   * apache  — reuse the Apache already on the box (auto-detected). Does NOT
#               touch your other Apache sites.
#   * nginx   — install and configure Nginx.
#   * none    — set up the app + services only; wire your own proxy to
#               127.0.0.1:8000 (API, ROOT_PATH=/api) and :8501 (admin).
#
# Idempotent: safe to re-run. An existing data/glassdb.db is preserved.
#
set -euo pipefail

DOMAIN="glassdatabase.org"
WEBSERVER=""
args=()
while [ $# -gt 0 ]; do
    case "$1" in
        --webserver) WEBSERVER="${2:-}"; shift 2 ;;
        --webserver=*) WEBSERVER="${1#*=}"; shift ;;
        *) args+=("$1"); shift ;;
    esac
done
[ "${#args[@]}" -gt 0 ] && DOMAIN="${args[0]}"

APP_USER="glassdb"
APP_DIR="/opt/glassdatabase"
WEB_GROUP="www-data"     # web server runs as this on Debian/Ubuntu (apache + nginx)
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say() { printf "\n\033[1;32m==>\033[0m %s\n" "$*"; }
warn() { printf "\n\033[1;33m!!\033[0m %s\n" "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "Please run with sudo/root."; exit 1; }

# --- sanity: is the full project here, not just deploy/? --------------------
# (Run from the project root: `sudo bash deploy/install.sh <domain>`.)
missing=""
for need in requirements.txt central/ingest.py api/main.py admin/app.py; do
    [ -e "$SRC/$need" ] || missing="$missing $need"
done
if [ -n "$missing" ]; then
    echo "ERROR: '$SRC' doesn't look like the glass-central project."
    echo "       Missing:$missing"
    echo
    echo "You likely copied only the deploy/ folder. Put the WHOLE glass-central"
    echo "folder on the server, then run from its root, e.g.:"
    echo "    tar xzf glass-central.tar.gz && cd glass-central"
    echo "    sudo bash deploy/install.sh $DOMAIN"
    exit 1
fi

# --- auto-detect the web server if not specified ---------------------------
if [ -z "$WEBSERVER" ]; then
    if systemctl is-active --quiet apache2 || command -v apache2ctl >/dev/null 2>&1; then
        WEBSERVER="apache"
    elif command -v nginx >/dev/null 2>&1; then
        WEBSERVER="nginx"
    else
        WEBSERVER="nginx"   # nothing present -> install nginx
    fi
fi
say "Domain: $DOMAIN   |   Web server: $WEBSERVER"

# --- base packages (web-server-agnostic) -----------------------------------
say "Installing base packages"
export DEBIAN_FRONTEND=noninteractive
# A broken third-party apt source (a renamed or deprecated PPA, a missing signing key) makes
# `apt-get update` exit non-zero. Under `set -e` that used to stop the whole deploy before any
# file was copied, so warn and carry on with the package lists already on disk; the install
# below still fails loudly if a package we actually need is missing.
if ! apt-get update -qq; then
    warn "apt-get update reported errors (see the E: lines above) - continuing with the existing package lists."
    warn "If a repository was renamed, accept it once with:  apt-get update --allow-releaseinfo-change"
fi
apt-get install -y -qq python3 python3-venv python3-pip rsync apache2-utils openssl certbot ffmpeg
# PWA layer for Glowtbook (mobile install): head-injection + static asset serving
a2enmod substitute filter headers alias >/dev/null 2>&1 || true

# --- service user + app dir ------------------------------------------------
say "Creating service user '$APP_USER' and $APP_DIR"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR/data" "$APP_DIR/public"
mkdir -p "$APP_DIR/data/dip_media" "$APP_DIR/data/aip_bags" "$APP_DIR/data/c2pa" "$APP_DIR/data/wikibase" "$APP_DIR/data/capture_manifests"

# --- copy app (preserve an existing DB + generated media/certs) -------------
say "Copying application to $APP_DIR (preserving any existing database)"
rsync -a --delete \
    --exclude '.venv' --exclude '__pycache__' --exclude '.git' \
    --exclude 'data/glassdb.db' --exclude 'data/glassdb.db-*' \
    --exclude 'data/glowtbook_demo.db' --exclude 'data/glowtbook_demo.db-*' \
    --exclude 'data/glowtbook_media' --exclude 'data/dip_media' \
    --exclude 'data/aip_bags' --exclude 'data/c2pa' \
    --exclude 'data/splat_media' --exclude 'data/wikibase' \
    --exclude '.env' --exclude '.htpasswd' \
    --exclude '.streamlit/secrets.toml' \
    --exclude 'public' \
    "$SRC/" "$APP_DIR/"
cp "$SRC/deploy/landing-index.html" "$APP_DIR/public/index.html"
# Blog: render blog/posts/*.md straight into public/blog and refresh the homepage's "From the
# blog" block (stdlib only, so any python3 works). Built into the runtime, never into $SRC, so
# the source checkout stays clean for the next `git pull`. --prune removes the page of a post
# that is now a draft or scheduled for later; glassdb-blog.timer repeats this every morning so
# a scheduled post goes live on its date without a deploy. The committed output is the fallback.
mkdir -p "$APP_DIR/public/blog"
if ! ( cd "$APP_DIR" && TZ=America/New_York python3 -m scripts.build_blog --out "$APP_DIR/public/blog" \
        --landing "$APP_DIR/public/index.html" --prune >/dev/null 2>&1 ); then
    warn "blog build failed — using the committed deploy/blog/"
    rsync -a --delete "$SRC/deploy/blog/" "$APP_DIR/public/blog/"
fi
cp "$SRC/deploy/landing-logo.svg" "$APP_DIR/public/logo.svg"
[ -f "$SRC/deploy/paper.css" ] && cp "$SRC/deploy/paper.css" "$APP_DIR/public/paper.css"
# shared client helper for the static pages (sign-in chip, authenticated fetch, pairing tokens)
[ -f "$SRC/deploy/site.js" ] && cp "$SRC/deploy/site.js" "$APP_DIR/public/site.js"
# 3D view prototype: the page and the demo splat
[ -f "$SRC/deploy/splat.html" ] && cp "$SRC/deploy/splat.html" "$APP_DIR/public/splat.html"
if [ -d "$SRC/deploy/splat" ]; then
    mkdir -p "$APP_DIR/public/splat"
    cp "$SRC/deploy/splat/"* "$APP_DIR/public/splat/" 2>/dev/null || true
fi
# Homepage pictures (section cards, featured field note)
if [ -d "$SRC/deploy/img" ]; then
    mkdir -p "$APP_DIR/public/img"
    cp -r "$SRC/deploy/img/." "$APP_DIR/public/img/"
fi
# Homepage 'digital barcoding' screenshots
if [ -d "$SRC/deploy/barcoding" ]; then
    mkdir -p "$APP_DIR/public/barcoding"
    cp "$SRC/deploy/barcoding/"*.jpg "$APP_DIR/public/barcoding/" 2>/dev/null || true
fi

# Serve the object-fingerprint capture apps (they need the camera, so they run as
# standalone browser pages, not inside the Streamlit iframe). Prefer the copies
# vendored in this repo (kept current/patched); fall back to the package's.
mkdir -p "$APP_DIR/public/fingerprint"
if [ -f "$SRC/deploy/fingerprint-web/enroll.html" ]; then
    cp "$SRC/deploy/fingerprint-web/enroll.html" "$APP_DIR/public/fingerprint/enroll.html"
    cp "$SRC/deploy/fingerprint-web/verify.html" "$APP_DIR/public/fingerprint/verify.html"
    [ -f "$SRC/deploy/fingerprint-web/glassid-kit.js" ] && cp "$SRC/deploy/fingerprint-web/glassid-kit.js" "$APP_DIR/public/fingerprint/glassid-kit.js"
    [ -f "$SRC/deploy/graph.html" ] && cp "$SRC/deploy/graph.html" "$APP_DIR/public/graph.html"
    [ -f "$SRC/deploy/games.html" ] && cp "$SRC/deploy/games.html" "$APP_DIR/public/games.html"
    [ -f "$SRC/deploy/collection.html" ] && cp "$SRC/deploy/collection.html" "$APP_DIR/public/collection.html"
    [ -f "$SRC/deploy/account.html" ] && cp "$SRC/deploy/account.html" "$APP_DIR/public/account.html"
    [ -f "$SRC/deploy/record.html" ] && cp "$SRC/deploy/record.html" "$APP_DIR/public/record.html"
    [ -f "$SRC/deploy/maker.html" ] && cp "$SRC/deploy/maker.html" "$APP_DIR/public/maker.html"
    [ -f "$SRC/deploy/stats.html" ] && cp "$SRC/deploy/stats.html" "$APP_DIR/public/stats.html"
    [ -f "$SRC/deploy/infrastructure.html" ] && cp "$SRC/deploy/infrastructure.html" "$APP_DIR/public/infrastructure.html"
    [ -f "$SRC/deploy/tour.html" ] && cp "$SRC/deploy/tour.html" "$APP_DIR/public/tour.html"
    [ -f "$SRC/deploy/review.html" ] && cp "$SRC/deploy/review.html" "$APP_DIR/public/review.html"
    [ -f "$SRC/deploy/wikibase.html" ] && cp "$SRC/deploy/wikibase.html" "$APP_DIR/public/wikibase.html"
    [ -f "$SRC/deploy/events-admin.html" ] && cp "$SRC/deploy/events-admin.html" "$APP_DIR/public/events-admin.html"
    [ -f "$SRC/deploy/datasets.html" ] && cp "$SRC/deploy/datasets.html" "$APP_DIR/public/datasets.html"
    [ -f "$SRC/deploy/analytics.html" ] && cp "$SRC/deploy/analytics.html" "$APP_DIR/public/analytics.html"
    [ -f "$SRC/deploy/captures.html" ] && cp "$SRC/deploy/captures.html" "$APP_DIR/public/captures.html"
    [ -f "$SRC/deploy/events.html" ] && cp "$SRC/deploy/events.html" "$APP_DIR/public/events.html"
    [ -f "$SRC/deploy/register.html" ] && cp "$SRC/deploy/register.html" "$APP_DIR/public/register.html"
    [ -f "$SRC/deploy/studios.html" ] && cp "$SRC/deploy/studios.html" "$APP_DIR/public/studios.html"
    [ -f "$SRC/deploy/shop.html" ] && cp "$SRC/deploy/shop.html" "$APP_DIR/public/shop.html"
    [ -f "$SRC/deploy/shop-costs.html" ] && cp "$SRC/deploy/shop-costs.html" "$APP_DIR/public/shop-costs.html"
    [ -f "$SRC/deploy/shop-prompts.md" ] && cp "$SRC/deploy/shop-prompts.md" "$APP_DIR/public/shop-prompts.md"
    [ -f "$SRC/deploy/SHOP-PARTS.md" ] && cp "$SRC/deploy/SHOP-PARTS.md" "$APP_DIR/public/SHOP-PARTS.md"
    # the equipment builds: the page, the one-file document and the parts JSON it reads
    [ -f "$SRC/deploy/shop-build.html" ] && cp "$SRC/deploy/shop-build.html" "$APP_DIR/public/shop-build.html"
    [ -f "$SRC/deploy/SHOP-BUILD.md" ] && cp "$SRC/deploy/SHOP-BUILD.md" "$APP_DIR/public/SHOP-BUILD.md"
    if [ -d "$SRC/deploy/shop-build" ]; then mkdir -p "$APP_DIR/public/shop-build"; cp "$SRC/deploy/shop-build/"* "$APP_DIR/public/shop-build/" 2>/dev/null || true; fi
    if [ -d "$SRC/deploy/shop-diagrams" ]; then mkdir -p "$APP_DIR/public/shop-diagrams"; cp "$SRC/deploy/shop-diagrams/"* "$APP_DIR/public/shop-diagrams/" 2>/dev/null || true; fi
    # the Photo Mat: the front, the back (QR + instructions), both as one two-sided PDF, and the walk-around training page
    for f in capture-mat.pdf capture-mat-back.pdf capture-mat-back.png capture-mat-2sided.pdf walkaround.html; do
        [ -f "$SRC/deploy/fingerprint-web/$f" ] && cp "$SRC/deploy/fingerprint-web/$f" "$APP_DIR/public/fingerprint/$f"
    done
    echo "  installed vendored fingerprint capture apps"
elif "$APP_DIR/.venv/bin/python" -c "import object_fingerprint" 2>/dev/null; then
    "$APP_DIR/.venv/bin/python" - "$APP_DIR/public/fingerprint" <<'PYFP'
import sys, shutil
import object_fingerprint as ofp
dest = sys.argv[1]
for kind in ("enroll", "verify"):
    shutil.copy(ofp.capture_app(kind), f"{dest}/{kind}.html")
print("  copied fingerprint capture apps from the package ->", dest)
PYFP
else
    echo "  object-fingerprint capture apps unavailable; skipped"
fi
if [ ! -f "$APP_DIR/data/glassdb.db" ] && [ -f "$SRC/data/glassdb.db" ]; then
    cp "$SRC/data/glassdb.db" "$APP_DIR/data/glassdb.db"
    say "Seeded initial database from the shipped glassdb.db"
elif [ -f "$APP_DIR/data/glassdb.db" ]; then
    say "Kept existing server database"
else
    warn "No data/glassdb.db yet. Build it after install with:"
    echo "   sudo -u $APP_USER $APP_DIR/.venv/bin/python -m central.ingest build --uploads <xlsx-folder>"
fi

# --- venv + deps -----------------------------------------------------------
say "Creating virtualenv and installing requirements"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# --- environment file ------------------------------------------------------
ENV_FILE="$APP_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" <<EOF
GLASSDB_PATH=$APP_DIR/data/glassdb.db
ROOT_PATH=/api
GLASSDB_ADMIN_TOKEN=$(openssl rand -hex 24)
# Object contributions: reviewed before going public (1) or published immediately (0)
GLASSDB_MODERATION=1
# Public base URL (used to build verifiable image/video links)
PUBLIC_BASE_URL=https://$DOMAIN
# --- AIP -> MinIO / S3 (optional; leave blank to keep bags local) ----------
# MINIO_ENDPOINT=minio.host:9000
# MINIO_ACCESS_KEY=
# MINIO_SECRET_KEY=
# MINIO_BUCKET=glassdb-aip
# MINIO_SECURE=1
# --- Discord submission notifications (optional) ---------------------------
# DISCORD_WEBHOOK_URL=
# For Turso instead of the local file, set these and \`pip install libsql\`:
# TURSO_DATABASE_URL=
# TURSO_AUTH_TOKEN=
# Studios-map basemap tiles (client-side key; lock it to your domain in the
# provider dashboard). CARTO dark, keyed (get a key at carto.com/basemaps/apikey):
#MAP_TILES_URL=https://{s}.basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}{r}.png?key=YOUR_CARTO_KEY
#MAP_TILES_ATTRIBUTION=&copy; OpenStreetMap &copy; CARTO &middot; The Glass Database

EOF
    say "Wrote $ENV_FILE with a fresh API admin token (X-API-Key)"
else
    say "Kept existing $ENV_FILE"
    # older .env files predate these; sign-in needs both to be right
    if ! grep -q '^PUBLIC_BASE_URL=' "$ENV_FILE"; then
        echo "PUBLIC_BASE_URL=https://$DOMAIN" >> "$ENV_FILE"; say "Added PUBLIC_BASE_URL=https://$DOMAIN to .env"
    fi
    if ! grep -q '^GLASSDB_SESSION_SECRET=' "$ENV_FILE" && ! grep -q '^GLASSDB_ADMIN_TOKEN=[^c]' "$ENV_FILE"; then
        echo "GLASSDB_SESSION_SECRET=$(openssl rand -hex 32)" >> "$ENV_FILE"; say "Added GLASSDB_SESSION_SECRET to .env"
    fi
fi

# --- admin web login (basic auth) ------------------------------------------
HTPASSWD="$APP_DIR/.htpasswd"
ADMIN_PW=""
if [ ! -f "$HTPASSWD" ]; then
    ADMIN_PW="$(openssl rand -base64 12)"
    htpasswd -bc "$HTPASSWD" admin "$ADMIN_PW" >/dev/null 2>&1
fi

# --- ownership -------------------------------------------------------------
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 600 "$ENV_FILE"; chown "$APP_USER:$APP_USER" "$ENV_FILE"
# the web server (www-data) must be able to READ the htpasswd file:
chown "$APP_USER:$WEB_GROUP" "$HTPASSWD"; chmod 640 "$HTPASSWD"

# --- systemd services (identical for every web server) ---------------------
say "Installing systemd services"
for svc in api admin explore glowtbook; do
    cp "$APP_DIR/deploy/glassdb-$svc.service" /etc/systemd/system/
done
systemctl daemon-reload
systemctl enable glassdb-api.service glassdb-admin.service \
                 glassdb-explore.service glassdb-glowtbook.service >/dev/null 2>&1 || true
# RESTART (not just enable --now): on an update the services are already running,
# and `enable --now` is a no-op for a running unit — so it would keep the OLD code
# in memory. Streamlit re-reads the main app.py per rerun but NOT imported modules,
# so a restart is required for changes to central/, glowtbook/, etc. to take effect.
systemctl restart glassdb-api.service glassdb-admin.service \
                  glassdb-explore.service glassdb-glowtbook.service
# Scheduled blog posts: rebuild public/blog every morning (Eastern), so a post dated in the
# future appears on that date. Persistent=true catches up after the server was off.
cp "$APP_DIR/deploy/glassdb-blog.service" "$APP_DIR/deploy/glassdb-blog.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now glassdb-blog.timer >/dev/null 2>&1 || warn "could not enable glassdb-blog.timer"

# --- reverse proxy ---------------------------------------------------------
CERTBOT_CMD=""

setup_apache() {
    say "Configuring Apache (existing sites left untouched)"
    command -v apache2ctl >/dev/null 2>&1 || apt-get install -y -qq apache2
    apt-get install -y -qq python3-certbot-apache >/dev/null 2>&1 || true
    a2enmod proxy proxy_http proxy_wstunnel headers ssl deflate expires rewrite >/dev/null
    cp "$APP_DIR/deploy/apache-glassdatabase-proxy.conf" /etc/apache2/glassdatabase-proxy.conf
    # certbot's :443 vhost is a copy of the :80 one. A copy made before the shared snippet
    # existed carries its own stale rules and never sees a route added since (over https no
    # pretty URL and no /record/<gid> resolved, while http only redirected). Every enabled
    # vhost for the domain reads the snippet; the file is backed up first and put back if
    # Apache objects to the result.
    local f bak
    for f in /etc/apache2/sites-enabled/*.conf; do
        [ -f "$f" ] || continue
        grep -Eq "^[[:space:]]*ServerName[[:space:]]+$DOMAIN([[:space:]]|$)" "$f" || continue
        grep -q "glassdatabase-proxy.conf" "$f" && continue
        bak="$(readlink -f "$f").bak-$(date +%Y%m%d%H%M%S)"
        cp -p "$f" "$bak"
        sed -i --follow-symlinks -E \
            "0,/^([[:space:]]*)ServerName[[:space:]]+$DOMAIN([[:space:]]|$).*/s//&\n\1IncludeOptional \/etc\/apache2\/glassdatabase-proxy.conf/" "$f"
        if apache2ctl configtest >/dev/null 2>&1; then
            say "Added the shared proxy snippet to $(basename "$f") — it carried its own copy of the rules (backup: $bak)"
        else
            cp -p "$bak" "$f"
            warn "Apache rejected $(basename "$f") with the snippet added; the previous file is back. Add" \
                 "'IncludeOptional /etc/apache2/glassdatabase-proxy.conf' inside its <VirtualHost *:443> by hand."
        fi
    done
    local site="/etc/apache2/sites-available/glassdatabase.conf"
    sed "s/glassdatabase\.org/$DOMAIN/g" \
        "$APP_DIR/deploy/apache-glassdatabase.conf" > "$site"
    if apache2ctl -S 2>/dev/null | grep -qi "namevhost $DOMAIN "; then
        warn "An Apache vhost for $DOMAIN already exists. Review $site before enabling."
    fi
    a2ensite glassdatabase.conf >/dev/null
    apache2ctl configtest
    systemctl reload apache2
    CERTBOT_CMD="sudo certbot --apache -d $DOMAIN -d www.$DOMAIN"
}

setup_nginx() {
    say "Configuring Nginx"
    command -v nginx >/dev/null 2>&1 || apt-get install -y -qq nginx
    apt-get install -y -qq python3-certbot-nginx >/dev/null 2>&1 || true
    local site="/etc/nginx/sites-available/glassdatabase.conf"
    sed "s/glassdatabase\.org/$DOMAIN/g" \
        "$APP_DIR/deploy/nginx-glassdatabase.conf" > "$site"
    ln -sf "$site" /etc/nginx/sites-enabled/glassdatabase.conf
    rm -f /etc/nginx/sites-enabled/default
    nginx -t
    systemctl reload nginx
    CERTBOT_CMD="sudo certbot --nginx -d $DOMAIN -d www.$DOMAIN"
}

case "$WEBSERVER" in
    apache) setup_apache ;;
    nginx)  setup_nginx ;;
    none)   say "Skipping proxy setup (--webserver none)" ;;
    *) echo "Unknown --webserver '$WEBSERVER' (use apache|nginx|none)"; exit 1 ;;
esac

# --- firewall (best effort) ------------------------------------------------
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    if [ "$WEBSERVER" = "apache" ]; then ufw allow 'Apache Full' >/dev/null 2>&1 || true
    elif [ "$WEBSERVER" = "nginx" ]; then ufw allow 'Nginx Full' >/dev/null 2>&1 || true
    fi
fi

# --- summary ---------------------------------------------------------------
say "Done. Services:"
systemctl --no-pager --lines=0 status glassdb-api glassdb-admin glassdb-explore glassdb-glowtbook 2>/dev/null | grep -E "glassdb|Active" || true

echo
echo "  Glass Database app tier is running (API :8000, admin :8501, explore :8502, glowtbook :8503)."
if [ "$WEBSERVER" = "none" ]; then
    echo "  Wire your own proxy to those localhost ports (see deploy/*.conf for the paths)."
else
    echo "  Live over HTTP via $WEBSERVER:"
    echo "    • Home      : http://$DOMAIN/"
    echo "    • API       : http://$DOMAIN/api/      (docs: /api/docs)"
    echo "    • Explore   : http://$DOMAIN/explore/"
    echo "    • Glowtbook : http://$DOMAIN/glowtbook/  (shared demo)"
    echo "    • Admin     : http://$DOMAIN/review.html  (sign in with an admin email; the old console is at /admin/${ADMIN_PW:+, login admin / $ADMIN_PW})"
    echo
    echo "  Enable HTTPS once DNS for $DOMAIN points here:"
    echo "    $CERTBOT_CMD"
fi
echo
echo "  Manage:"
echo "    sudo systemctl restart glassdb-api glassdb-admin"
echo "    sudo journalctl -u glassdb-api -f"
echo "    sudo -u $APP_USER $APP_DIR/.venv/bin/python -m central.ingest list"
echo
echo "  API admin key (X-API-Key, unlocks restricted data) is in $ENV_FILE."
[ -n "$ADMIN_PW" ] && echo "  NOTE: save the admin web password above; change it with: sudo htpasswd $HTPASSWD admin"
