#!/bin/bash
set -euo pipefail

APP_DIR=/var/www/html
cd "$APP_DIR"

log() { printf '[flarum-init] %s\n' "$*"; }
die() { printf '[flarum-init] 错误: %s\n' "$*" >&2; exit 1; }

run_php() {
    runuser -u www-data -- env HOME=/var/www "$@"
}

# 修复挂载卷权限（命名卷首次创建时可能为 root 所有）
mkdir -p \
    storage/cache \
    storage/formatter \
    storage/less \
    storage/locale \
    storage/logs \
    storage/sessions \
    storage/tmp \
    storage/views \
    public/assets
chown -R www-data:www-data storage public/assets

# ---------- 数据库配置 ----------
DB_DRIVER="${FLARUM_DB_DRIVER:-}"
if [ -z "$DB_DRIVER" ]; then
    if [ -n "${FLARUM_DB_HOST:-}" ]; then
        DB_DRIVER=mysql
    else
        DB_DRIVER=sqlite
    fi
fi

case "$DB_DRIVER" in
    sqlite)
        DB_HOST=""
        DB_PORT=""
        DB_NAME="${FLARUM_DB_NAME:-storage/flarum.sqlite}"
        DB_USER=""
        DB_PASSWORD=""
        DB_PREFIX="${FLARUM_DB_PREFIX:-}"
        DB_SCHEMA=""
        ;;
    mysql|mariadb)
        DB_HOST="${FLARUM_DB_HOST:-}"
        [ -n "$DB_HOST" ] || die "FLARUM_DB_HOST 未设置（使用 ${DB_DRIVER} 时必须提供数据库主机）"
        DB_PORT="${FLARUM_DB_PORT:-3306}"
        DB_NAME="${FLARUM_DB_NAME:-flarum}"
        DB_USER="${FLARUM_DB_USER:-flarum}"
        DB_PASSWORD="${FLARUM_DB_PASSWORD:-}"
        DB_PREFIX="${FLARUM_DB_PREFIX:-}"
        DB_SCHEMA=""
        ;;
    pgsql)
        DB_HOST="${FLARUM_DB_HOST:-}"
        [ -n "$DB_HOST" ] || die "FLARUM_DB_HOST 未设置（使用 pgsql 时必须提供数据库主机）"
        DB_PORT="${FLARUM_DB_PORT:-5432}"
        DB_NAME="${FLARUM_DB_NAME:-flarum}"
        DB_USER="${FLARUM_DB_USER:-flarum}"
        DB_PASSWORD="${FLARUM_DB_PASSWORD:-}"
        DB_PREFIX="${FLARUM_DB_PREFIX:-}"
        DB_SCHEMA="${FLARUM_DB_SCHEMA:-public}"
        ;;
    *)
        die "不支持的 FLARUM_DB_DRIVER=${DB_DRIVER}（可选：mysql、mariadb、pgsql、sqlite）"
        ;;
esac

export FLARUM_DB_DRIVER="$DB_DRIVER"
export FLARUM_DB_HOST="$DB_HOST"
export FLARUM_DB_PORT="$DB_PORT"
export FLARUM_DB_NAME="$DB_NAME"
export FLARUM_DB_USER="$DB_USER"
export FLARUM_DB_PASSWORD="$DB_PASSWORD"
export FLARUM_DB_PREFIX="$DB_PREFIX"
export FLARUM_DB_SCHEMA="$DB_SCHEMA"

IMAGE_REV="${FLARUM_IMAGE_REV:-unknown}"
STAMP_FILE="$APP_DIR/storage/.flarum-image-rev"
MEILI_URL="${FLARUM_MEILISEARCH_URL:-}"
MEILI_KEY="${FLARUM_MEILISEARCH_KEY:-}"
MEILI_INDEX="${FLARUM_MEILISEARCH_INDEX:-flarum_discussions}"
MEILI_STAMP="$APP_DIR/storage/.flarum-meili-config"
REDIS_HOST="${FLARUM_REDIS_HOST:-${REDIS_HOST:-${REDIS_DB_HOST:-}}}"
REDIS_PORT="${FLARUM_REDIS_PORT:-${REDIS_PORT:-${REDIS_DB_PORT:-6379}}}"

wait_for_redis() {
    [ -n "$REDIS_HOST" ] || return 0
    log "等待 Redis ${REDIS_HOST}:${REDIS_PORT} 就绪..."
    local i
    for i in $(seq 1 30); do
        if timeout 2 bash -c "exec 3<>/dev/tcp/${REDIS_HOST}/${REDIS_PORT}" >/dev/null 2>&1; then
            log "Redis 连接就绪：缓存/会话/队列/设置缓存将使用 Redis"
            return 0
        fi
        sleep 2
    done
    log "警告: Redis ${REDIS_HOST}:${REDIS_PORT} 无法连接；缓存/会话/队列可能失败，请检查后重启容器"
    return 0
}

QUEUE_WORKER_LOG="$APP_DIR/storage/logs/queue-worker.log"

start_queue_worker() {
    [ -n "$REDIS_HOST" ] || return 0
    log "启动 Redis 队列 worker（日志：storage/logs/queue-worker.log）..."
    touch "$QUEUE_WORKER_LOG" 2>/dev/null || true
    chown www-data:www-data "$QUEUE_WORKER_LOG" 2>/dev/null || true
    (
        # 守护循环不能继承父脚本的 set -e：worker 任何非零退出都必须继续重启
        set +e
        while true; do
            run_php php flarum queue:work --sleep=1 --tries=3 --timeout=90 --max-time=3600 --memory=512 >>"$QUEUE_WORKER_LOG" 2>&1
            code=$?
            printf '[%s] [queue-worker] queue:work exited with code %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$code" >>"$QUEUE_WORKER_LOG"
            if [ -f "$QUEUE_WORKER_LOG" ] && [ "$(stat -c%s "$QUEUE_WORKER_LOG" 2>/dev/null || echo 0)" -gt 10485760 ]; then
                mv "$QUEUE_WORKER_LOG" "${QUEUE_WORKER_LOG}.1"
                touch "$QUEUE_WORKER_LOG"
            fi
            sleep 2
        done
    ) &
}

start_scheduler() {
    log "启动 Flarum 调度器（每 60 秒执行 schedule:run）..."
    (
        sleep 5
        while true; do
            if ! run_php php flarum schedule:run; then
                log "警告: schedule:run 执行失败"
            fi
            sleep 60
        done
    ) &
}

configure_meilisearch() {
    [ -n "$MEILI_URL" ] || return 0

    local desired current
    desired="$(printf '%s|%s|%s' "${MEILI_URL%/}" "$MEILI_INDEX" "$MEILI_KEY" | sha256sum | cut -d' ' -f1)"
    current="$(cat "$MEILI_STAMP" 2>/dev/null || true)"
    if [ "$desired" = "$current" ]; then
        return 0
    fi

    log "等待 Meilisearch 就绪: ${MEILI_URL}"
    local ready=0 i
    for i in $(seq 1 60); do
        if curl -fsS -m 2 "${MEILI_URL%/}/health" >/dev/null 2>&1; then
            ready=1
            break
        fi
        sleep 2
    done
    if [ "$ready" != "1" ]; then
        log "警告: Meilisearch 未就绪（${MEILI_URL}），跳过 cnsearch 配置；搜索将不可用，待 Meilisearch 恢复正常后重启容器即可重新配置"
        return 0
    fi

    log "配置 cnsearch 连接 Meilisearch（索引: ${MEILI_INDEX}）..."
    if ! run_php php flarum cnsearch:configure "${MEILI_URL%/}" --index="$MEILI_INDEX" --key="$MEILI_KEY"; then
        log "警告: cnsearch 配置失败"
        return 0
    fi
    log "重建 cnsearch 搜索索引..."
    if ! run_php php flarum cnsearch:reindex; then
        log "警告: cnsearch:reindex 失败，可稍后手动执行 php flarum cnsearch:reindex"
    fi
    printf '%s' "$desired" > "$MEILI_STAMP"
    chown www-data:www-data "$MEILI_STAMP"
}

wait_for_database() {
    [ "$DB_DRIVER" = "sqlite" ] && return 0
    log "等待数据库 ${DB_HOST}:${DB_PORT} 就绪..."
    local i
    for i in $(seq 1 60); do
        if php -r '
            $driver = getenv("FLARUM_DB_DRIVER");
            try {
                if ($driver === "pgsql") {
                    $dsn = sprintf("pgsql:host=%s;port=%s;dbname=%s", getenv("FLARUM_DB_HOST"), getenv("FLARUM_DB_PORT"), getenv("FLARUM_DB_NAME"));
                } else {
                    $dsn = sprintf("mysql:host=%s;port=%s;dbname=%s;charset=utf8mb4", getenv("FLARUM_DB_HOST"), getenv("FLARUM_DB_PORT"), getenv("FLARUM_DB_NAME"));
                }
                new PDO($dsn, getenv("FLARUM_DB_USER"), getenv("FLARUM_DB_PASSWORD"));
                exit(0);
            } catch (Throwable $e) {
                exit(1);
            }
        ' 2>/dev/null; then
            return 0
        fi
        sleep 2
    done
    die "等待数据库超时（${DB_HOST}:${DB_PORT}），请检查 FLARUM_DB_* 配置与数据库服务状态"
}

FIRST_INSTALL=0
if [ ! -f "$APP_DIR/config.php" ]; then
    FIRST_INSTALL=1
fi

wait_for_redis

if [ "$FIRST_INSTALL" = "1" ]; then
    log "首次启动：自动安装 Flarum（默认语言：${FLARUM_DEFAULT_LOCALE:-zh-Hans}）..."
    wait_for_database

    export FLARUM_BASE_URL="${FLARUM_BASE_URL:-http://localhost}"
    export FLARUM_FORUM_TITLE="${FLARUM_FORUM_TITLE:-Flarum 中文社区}"
    export FLARUM_DEFAULT_LOCALE="${FLARUM_DEFAULT_LOCALE:-zh-Hans}"
    export FLARUM_ADMIN_USER="${FLARUM_ADMIN_USER:-admin}"
    export FLARUM_ADMIN_EMAIL="${FLARUM_ADMIN_EMAIL:-admin@example.com}"

    GENERATED_PASSWORD=0
    if [ -n "${FLARUM_ADMIN_PASSWORD:-}" ]; then
        ADMIN_PASSWORD="$FLARUM_ADMIN_PASSWORD"
    else
        ADMIN_PASSWORD="$(php -r 'echo bin2hex(random_bytes(9));')"
        GENERATED_PASSWORD=1
    fi
    [ "${#ADMIN_PASSWORD}" -ge 8 ] || die "FLARUM_ADMIN_PASSWORD 至少需要 8 个字符"
    export FLARUM_ADMIN_PASSWORD="$ADMIN_PASSWORD"

    INSTALL_JSON="$(mktemp /tmp/flarum-install.XXXXXX.json)"
    export FLARUM_INSTALL_FILE="$INSTALL_JSON"

    if ! php -r '
        $extensions = [
            "flarum-approval",
            "flarum-bbcode",
            "flarum-emoji",
            "flarum-lang-english",
            "flarum-flags",
            "flarum-likes",
            "flarum-lock",
            "flarum-markdown",
            "flarum-mentions",
            "flarum-statistics",
            "flarum-sticky",
            "flarum-subscriptions",
            "flarum-suspend",
            "flarum-tags",
            "flarum-lang-chinese-simplified",
            "flectar-fancybox",
            "fof-formatting",
            "liufencn-mediaembed",
            "stezkoy-feed2forum",
            "fof-upload",
            "fof-sitemap",
            "fof-anti-spam",
            "fof-oauth",
            "fof-recaptcha",
            "tapao-auto-ai-moderation",
            "gitzaai-cnsearch",
        ];

        $driver = getenv("FLARUM_DB_DRIVER");
        $db = [
            "driver" => $driver,
            "database" => getenv("FLARUM_DB_NAME"),
            "prefix" => getenv("FLARUM_DB_PREFIX"),
        ];
        if ($driver !== "sqlite") {
            $db["host"] = getenv("FLARUM_DB_HOST");
            $db["port"] = (int) getenv("FLARUM_DB_PORT");
            $db["username"] = getenv("FLARUM_DB_USER");
            $db["password"] = getenv("FLARUM_DB_PASSWORD");
            if ($driver === "pgsql") {
                $db["search_path"] = getenv("FLARUM_DB_SCHEMA");
            }
        }

        $title = getenv("FLARUM_FORUM_TITLE");
        $config = [
            "debug" => false,
            "baseUrl" => getenv("FLARUM_BASE_URL"),
            "databaseConfiguration" => $db,
            "adminUser" => [
                "username" => getenv("FLARUM_ADMIN_USER"),
                "password" => getenv("FLARUM_ADMIN_PASSWORD"),
                "email" => getenv("FLARUM_ADMIN_EMAIL"),
            ],
            "settings" => [
                "default_locale" => getenv("FLARUM_DEFAULT_LOCALE"),
                "forum_title" => $title,
                "welcome_title" => "欢迎来到 " . $title,
                "welcome_message" => "这是一个全新的 Flarum 中文社区。登录管理后台即可自定义站点设置、扩展与外观。",
                "slug_driver_Flarum\\Discussion\\Discussion" => "id_only",
            ],
            "extensions" => implode(",", $extensions),
            "queue" => ["driver" => "sync"],
        ];

        $ok = file_put_contents(
            getenv("FLARUM_INSTALL_FILE"),
            json_encode($config, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT)
        );
        exit($ok === false ? 1 : 0);
    '; then
        rm -f "$INSTALL_JSON"
        die "生成安装配置失败"
    fi
    chown www-data:www-data "$INSTALL_JSON"
    chmod 600 "$INSTALL_JSON"

    log "执行 Flarum 安装并启用核心扩展..."
    if ! run_php php flarum install --file "$INSTALL_JSON"; then
        rm -f "$INSTALL_JSON"
        die "Flarum 安装失败，请检查上方日志"
    fi
    rm -f "$INSTALL_JSON"

    printf '%s' "$IMAGE_REV" > "$STAMP_FILE"
    chown www-data:www-data "$STAMP_FILE"

    if [ -n "$MEILI_URL" ]; then
        configure_meilisearch
    else
        log "提示: 未设置 FLARUM_MEILISEARCH_URL，cnsearch 搜索扩展已启用但尚未连接 Meilisearch，搜索请求会失败；使用仓库自带 docker-compose.yml（内置 Meilisearch）或设置该变量后重启即可"
    fi

    log "安装完成：站点地址 ${FLARUM_BASE_URL}，默认语言 ${FLARUM_DEFAULT_LOCALE}"
    if [ "$GENERATED_PASSWORD" = "1" ]; then
        log "================================================================"
        log "已自动创建管理员：${FLARUM_ADMIN_USER}（邮箱 ${FLARUM_ADMIN_EMAIL}）"
        log "随机初始密码：${ADMIN_PASSWORD}"
        log "请立即登录并修改密码（该密码仅在本次首次安装日志中显示）"
        log "================================================================"
    else
        log "管理员账号：${FLARUM_ADMIN_USER}（密码来自 FLARUM_ADMIN_PASSWORD）"
    fi
else
    log "检测到已有安装，检查数据库迁移..."
    wait_for_database

    MIGRATED=0
    for i in $(seq 1 30); do
        if run_php php flarum migrate >/dev/null 2>&1; then
            MIGRATED=1
            break
        fi
        sleep 2
    done
    if [ "$MIGRATED" != "1" ]; then
        die "执行数据库迁移失败，请检查数据库连接与 storage/logs 日志"
    fi
    log "数据库迁移检查完成"

    # 上游 SHA 不变但镜像模板/扩展可能已更新，且 storage/assets 是持久化卷，
    # 每次启动都重新发布资源并清缓存，避免旧编译产物导致样式/BBCode/设置缓存过期。
    log "发布扩展资源并重建缓存..."
    run_php php flarum assets:publish || log "警告: assets:publish 失败，首次访问时会按需重建"
    run_php php flarum cache:clear || log "警告: cache:clear 未完全成功，首次访问时会按需重建"
    printf '%s' "$IMAGE_REV" > "$STAMP_FILE"
    chown www-data:www-data "$STAMP_FILE"

    if [ -n "$MEILI_URL" ]; then
        configure_meilisearch
    fi
fi

start_queue_worker
start_scheduler

log "启动 Apache..."
exec apache2-foreground