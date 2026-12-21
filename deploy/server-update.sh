#!/usr/bin/env bash
# =============================================================================
# 在构建机（/opt/flarum）拉取上游 flarum/flarum 最新 2.x 源码，叠加 Docker 模板，
# 构建镜像并推送到腾讯云 CCR。
#
# 用法：
#   /opt/flarum/update.sh                # 拉取最新上游 -> 构建 -> 推送 latest/2.x-sha/v版本号
#   PUSH=0 /opt/flarum/update.sh         # 只构建，不推送
#   FORCE=1 /opt/flarum/update.sh        # 上游未变化时也强制重建
#
# 推送前需已执行：docker login ccr.ccs.tencentyun.com
# =============================================================================
set -euo pipefail

REPO="${FLARUM_REPO:-flarum/flarum}"
BRANCH="${FLARUM_BRANCH:-2.x}"
REGISTRY="${REGISTRY:-ccr.ccs.tencentyun.com}"
NAMESPACE="${TENCENT_NAMESPACE:-unlimited996}"
IMAGE="${REGISTRY}/${NAMESPACE}/flarum"
ROOT="${FLARUM_ROOT:-/opt/flarum}"
TEMPLATE="${ROOT}/template"
SRC="${ROOT}/src"
STATE="${ROOT}/build-state.json"
PUSH="${PUSH:-1}"
FORCE="${FORCE:-0}"

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*"; }
die() { printf '[%s] !! %s\n' "$(date '+%F %T')" "$*" >&2; exit 1; }

for cmd in curl jq docker tar; do
    command -v "$cmd" >/dev/null 2>&1 || die "缺少命令: $cmd"
done
[ -f "$TEMPLATE/Dockerfile" ] || die "缺少模板: $TEMPLATE/Dockerfile"

log "查询 ${REPO}@${BRANCH} 最新提交"
SHA="$(curl -fsSL --max-time 30 "https://api.github.com/repos/${REPO}/commits/${BRANCH}" | jq -r '.sha // empty')"
[ -n "$SHA" ] || die "无法获取 ${REPO}@${BRANCH} 最新提交"
SHORT="${SHA:0:7}"
STAMP_TAG="2.x-${SHORT}"

STATE_SHA="$(jq -r '.upstreamSha // empty' "$STATE" 2>/dev/null || true)"
NEED_BUILD=1
if [ "$FORCE" != "1" ] && [ "$STATE_SHA" = "$SHA" ] \
    && docker image inspect "${IMAGE}:${STAMP_TAG}" >/dev/null 2>&1; then
    log "上游未变化（${SHORT}），跳过构建"
    NEED_BUILD=0
fi

VERSION=""
if [ "$NEED_BUILD" = "1" ]; then
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT

    log "下载 ${REPO}@${SHA} 源码..."
    curl -fsSL --max-time 300 "https://codeload.github.com/${REPO}/tar.gz/${SHA}" -o "$TMP/src.tar.gz" \
        || die "下载源码失败"
    mkdir -p "$TMP/src"
    tar xzf "$TMP/src.tar.gz" --strip-components=1 -C "$TMP/src" || die "解压源码失败"
    cp -a "$TEMPLATE/." "$TMP/src/" || die "叠加模板失败"
    [ -f "$TMP/src/Dockerfile" ] || die "模板缺少 Dockerfile"

    log "开始构建镜像（上游提交 ${SHORT}）..."
    docker build --pull \
        --build-arg "FLARUM_UPSTREAM_SHA=${SHA}" \
        -t "${IMAGE}:latest" \
        -t "${IMAGE}:${STAMP_TAG}" \
        "$TMP/src" || die "docker build 失败"

    rm -rf "$SRC"
    mv "$TMP/src" "$SRC"
    trap - EXIT
    rm -rf "$TMP"

    VERSION="$(docker run --rm --entrypoint php "${IMAGE}:${STAMP_TAG}" \
        -r 'require "/var/www/html/vendor/autoload.php"; echo \Flarum\Foundation\Application::VERSION;' \
        2>/dev/null || true)"
    VERSION="$(printf '%s' "$VERSION" | tr -d '[:space:]')"
    if [ -n "$VERSION" ]; then
        docker tag "${IMAGE}:latest" "${IMAGE}:v${VERSION}"
        log "Flarum 版本: v${VERSION}"
    fi

    jq -n \
        --arg sha "$SHA" \
        --arg version "$VERSION" \
        --arg builtAt "$(date -Iseconds)" \
        '{upstreamSha: $sha, flarumVersion: $version, builtAt: $builtAt}' > "$STATE"
else
    VERSION="$(jq -r '.flarumVersion // empty' "$STATE" 2>/dev/null || true)"
fi

TAGS=("latest" "$STAMP_TAG")
if [ -n "$VERSION" ]; then
    TAGS+=("v${VERSION}")
fi

if [ "$PUSH" != "1" ]; then
    log "PUSH=${PUSH}，跳过推送。本地镜像: ${IMAGE}: ${TAGS[*]}"
    exit 0
fi

for t in "${TAGS[@]}"; do
    log "推送 ${IMAGE}:${t}"
    docker push "${IMAGE}:${t}" || die "推送 ${IMAGE}:${t} 失败（请检查 docker login ${REGISTRY}）"
done

# 清理旧的 flarum 构建标签（只保留当前 latest / sha / 版本号）
KEEP=" ${TAGS[*]} "
while IFS= read -r ref; do
    [ -n "$ref" ] || continue
    tag="${ref##*:}"
    case " $KEEP " in
        *" $tag "*) continue ;;
    esac
    log "清理旧标签 ${ref}"
    docker rmi "$ref" >/dev/null 2>&1 || true
done < <(docker images --format '{{.Repository}}:{{.Tag}}' "$IMAGE" 2>/dev/null || true)

log "完成: ${IMAGE}: ${TAGS[*]}"