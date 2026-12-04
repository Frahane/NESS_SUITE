mkdir -p ~/bin

cat > ~/bin/ness-serveo.sh <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
set -eu

DOMAIN="ness-suite-dev.serveousercontent.com"
LOCAL_PORT="${1:-5000}"
SSH_KEY="$HOME/.ssh/serveo_ed25519"

if ! command -v autossh >/dev/null 2>&1; then
    echo "Erreur : autossh n'est pas installé."
    exit 1
fi

if [ ! -f "$SSH_KEY" ]; then
    echo "Erreur : clé SSH introuvable : $SSH_KEY"
    exit 1
fi

echo "======================================"
echo " NESS SUITE - SERVEO TUNNEL"
echo "======================================"
echo "Domaine : https://${DOMAIN}"
echo "Port local : ${LOCAL_PORT}"
echo "Tunnel : ${DOMAIN}:80 -> 127.0.0.1:${LOCAL_PORT}"
echo "======================================"

export AUTOSSH_GATETIME=0
export AUTOSSH_POLL=30

exec autossh -M 0 -N -T \
    -i "$SSH_KEY" \
    -o IdentitiesOnly=yes \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=30 \
    -o ServerAliveCountMax=3 \
    -o ConnectTimeout=15 \
    -o StrictHostKeyChecking=accept-new \
    -R "${DOMAIN}:80:127.0.0.1:${LOCAL_PORT}" \
    serveo.net
EOF

chmod +x ~/bin/ness-serveo.sh