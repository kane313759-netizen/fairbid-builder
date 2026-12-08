#!/usr/bin/env bash
# Debian 12·13 VM 에서 실행한다: bash deploy/setup.sh [도메인]
# 도메인을 주지 않으면 VM 의 외부 IP 로 만든 <IP>.sslip.io 주소를 쓴다.
set -euo pipefail
cd "$(dirname "$0")"

. /etc/os-release
if [ "${ID}" != "debian" ]; then
  echo "Debian 에서만 실행할 수 있습니다 (지금은 ${ID})." >&2
  exit 1
fi

domain="${1:-}"
if [ -z "${domain}" ]; then
  ip="$(curl -fsS -m 10 -H 'Metadata-Flavor: Google' \
    http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip)"
  if ! [[ "${ip}" =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
    echo "VM 의 외부 IP 를 찾지 못했습니다." >&2
    exit 1
  fi
  domain="${ip//./-}.sslip.io"
fi
if ! [[ "${domain}" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])$ ]]; then
  echo "도메인 형식이 맞지 않습니다: ${domain}" >&2
  exit 1
fi

if ! sudo docker compose version >/dev/null 2>&1; then
  echo "Docker 를 설치합니다 (Docker 공식 저장소)."
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<REPO
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
REPO
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

# 전에 바꾼 설정(TOOL_PROFILE, MCP_TRANSPORT)은 남기고 DOMAIN 만 바꾼다
touch .env
{ grep -v '^DOMAIN=' .env || true; echo "DOMAIN=${domain}"; } > .env.new
mv .env.new .env
# 실제 서버 묶음이면 실제 서버 이미지로 바꾸고, 토큰이 없으면 VM 안에서 만든다(화면에 찍지 않음)
if [ -f ../BUNDLE.json ]; then
  set_env() { { grep -v "^$1=" .env || true; echo "$1=$2"; } > .env.new && mv .env.new .env; }
  set_env DOCKERFILE Dockerfile.real
  set_env MEM_LIMIT 3g  # 12/8 18차: 대화 20개 동시에 2g 에서 메모리 부족(exit 137)
  if ! grep -q '^MCP_AUTH_TOKEN=.\+' .env && ! grep -q '^ALLOW_ANONYMOUS=1' .env; then
    set_env MCP_AUTH_TOKEN "$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    echo "접속 토큰을 만들어 ~/fairbid-deploy/deploy/.env 의 MCP_AUTH_TOKEN 에 넣었습니다."
  fi
  chmod 600 .env
fi
# 12/5: 묶음의 파일 시각이 모두 0이라, 크기가 같은 파일(manifest 의 해시만 바뀐 경우)을 빌드가 옛것으로 둔 일이 있었다
# (빌드 도구가 파일 크기·시각이 같으면 보내지 않는다). 시각을 지금으로 바꾼 뒤 만든다
find .. -path ../deploy/.env -prune -o -type f -exec touch {} +
sudo docker compose up -d --build

echo "주소를 준비하고 있습니다 (최대 3분): https://${domain}/healthz"
for _ in $(seq 1 36); do
  if curl -fsS -m 5 "https://${domain}/healthz"; then
    path=mcp
    if grep -q '^MCP_TRANSPORT=sse' .env; then path=sse; fi
    echo
    echo "성공. 빌더에 넣을 주소: https://${domain}/${path}"
    exit 0
  fi
  sleep 5
done
echo "아직 접속되지 않습니다. 아래 기록을 Claude 에게 보내 주세요." >&2
sudo docker compose ps >&2
sudo docker compose logs --tail 40 >&2
exit 1
