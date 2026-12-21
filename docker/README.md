# Flarum 中文开箱即用 Docker 镜像

基于官方 `flarum/flarum` 2.x 骨架构建，运行环境为 PHP 8.4 + Apache。首次启动自动完成安装并默认使用简体中文，升级时只需拉取新镜像并重启容器。

- 镜像：`ccr.ccs.tencentyun.com/unlimited996/flarum`（标签：`latest`、`v2.1.0`、`2.x-<上游提交>`）
- 默认语言：`zh-Hans`（已预装并启用 `flarum-lang/chinese-simplified`）
- 首次启动自动安装：无需手动执行安装向导，管理员随机密码只在首次安装日志中打印一次

## 快速启动

```bash
docker compose up -d
docker logs flarum
```

查看日志中打印的管理员账号与随机初始密码（也可直接在 `docker-compose.yml` 中把 `FLARUM_ADMIN_PASSWORD` 改成至少 8 位的密码）。随后访问 <http://localhost:18080>，使用管理员账号登录并修改密码。

仓库根目录的 `docker-compose.yml` 使用固定写法（不含占位符），默认 SQLite + 内置 Meilisearch 服务，数据绑定挂载到宿主机 `./storage` 与 `./public/assets`（Meilisearch 使用命名卷 `meili-data`），首次启动会自动配置 `cnsearch` 并建立索引。部署到域名时，直接修改 `docker-compose.yml` 中的 `FLARUM_BASE_URL` 为实际访问地址（例如 `https://forum.example.com`）后重新 `docker compose up -d`。

群晖 Container Manager 请改用 `deploy/synology/docker-compose.yml`：只拉取远端镜像、不包含 `build:` 段，使用 `flarum-storage`、`flarum-assets`、`flarum-meilisearch` 命名卷，避免群晖不会自动创建 bind mount 目录的问题；需要修改站点地址、管理员密码或 Meilisearch 密钥时，直接编辑该文件对应行。

如需更安全的密钥，请把 `docker-compose.yml`（或群晖 compose）中 `FLARUM_MEILISEARCH_KEY` 与 `MEILI_MASTER_KEY` 两处同时改成同一个自己的随机密钥。

## 预装并默认启用的扩展

Flarum 2.1 兼容版本：

| 功能 | Composer 包 | 说明 |
| --- | --- | --- |
| 简体中文 | `flarum-lang/chinese-simplified` | 默认语言 zh-Hans |
| 图片灯箱 | `flectar/flarum-fancybox` | 替代仅支持 1.x 的 `malago/flarum-ext-fancybox` |
| 富文本/媒体嵌入基础 | `fof/formatting` | Flarum 2 官方替代 `s9e/flarum-ext-mediaembed`，提供 s9e MediaEmbed 等插件 |
| 中文站点媒体嵌入 | `liufencn/flarum-mediaembed` | 补全 B 站、AcFun、腾讯视频、网易云音乐、西瓜视频（依赖 `fof/formatting`） |
| 订阅源转帖子 | `stezkoy/flarum-feed2forum` | Feed2Forum |
| 文件上传 | `fof/upload` | FoF Upload |
| 站点地图 | `fof/sitemap` | FoF Sitemap |
| 反垃圾 | `fof/anti-spam` | 官方合并后继版，替代已废弃的 `fof/stopforumspam`，含 StopForumSpam 校验 |
| 第三方登录 | `fof/oauth` | FoF OAuth |
| 人机验证 | `fof/recaptcha` | FoF reCAPTCHA |
| AI 自动审核 | `tapao/auto-ai-moderation` | 替代仅支持 1.x 的 Auto Moderator |
| Meilisearch 中文搜索 | `gitzaai/cnsearch` | 替代不存在的 `blomstra/search-meilisearch` |

说明：`fof/oauth`、`fof/recaptcha`、`tapao/auto-ai-moderation`、`stezkoy/flarum-feed2forum` 等需要在管理后台填写各自的密钥/服务地址（如 OpenAI、reCAPTCHA）后才会实际调用外部服务；扩展本身已安装并启用。`gitzaai/cnsearch` 已随镜像启用：使用 `docker-compose.yml` 时会自动等待内置 Meilisearch 就绪、写入连接配置并重建索引；若单独 `docker run`，请设置 `FLARUM_MEILISEARCH_URL`、`FLARUM_MEILISEARCH_KEY` 指向可用的 Meilisearch，否则搜索请求会因未配置而失败。

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FLARUM_BASE_URL` | `http://localhost`（compose 中为 `http://localhost:18080`） | 站点对外访问地址，首次安装时写入 `config.php` |
| `FLARUM_FORUM_TITLE` | `Flarum 中文社区` | 站点标题 |
| `FLARUM_DEFAULT_LOCALE` | `zh-Hans` | 默认语言 |
| `FLARUM_DB_DRIVER` | 未设置时有 `FLARUM_DB_HOST` 则 `mysql`，否则 `sqlite` | `mysql` / `mariadb` / `pgsql` / `sqlite` |
| `FLARUM_DB_HOST` | 无 | 数据库主机（非 SQLite 时必填） |
| `FLARUM_DB_PORT` | `3306`（pgsql 为 `5432`） | 数据库端口 |
| `FLARUM_DB_NAME` | SQLite 为 `storage/flarum.sqlite`，其他为 `flarum` | 数据库名/路径 |
| `FLARUM_DB_USER` | `flarum` | 数据库用户 |
| `FLARUM_DB_PASSWORD` | 无 | 数据库密码 |
| `FLARUM_DB_PREFIX` | 空 | 表前缀 |
| `FLARUM_DB_SCHEMA` | `public` | 仅 pgsql |
| `FLARUM_ADMIN_USER` | `admin` | 首次安装创建的管理员用户名 |
| `FLARUM_ADMIN_EMAIL` | `admin@example.com` | 管理员邮箱 |
| `FLARUM_ADMIN_PASSWORD` | 留空时自动生成随机密码 | 管理员初始密码（>= 8 位） |
| `FLARUM_MEILISEARCH_URL` | compose 中为 `http://meilisearch:7700` | Meilisearch 地址，设置后自动配置 cnsearch 并重建索引 |
| `FLARUM_MEILISEARCH_KEY` | compose 中为 `flarum-meilisearch-change-me-2026` | Meilisearch 主密钥/API Key |
| `FLARUM_MEILISEARCH_INDEX` | `flarum_discussions` | cnsearch 使用的索引名 |
| `REDIS_HOST`（或 `FLARUM_REDIS_HOST`） | 留空时不启用 Redis | Redis 主机；设置后自动启用 `fof/redis` 的 Redis 缓存/会话/队列/设置缓存并启动队列 worker |
| `REDIS_PORT`（或 `FLARUM_REDIS_PORT`） | `6379` | Redis 端口 |
| `REDIS_PASSWORD`（或 `FLARUM_REDIS_PASSWORD`） | 空 | Redis 密码；也兼容 `REDIS_DB_HOST` / `REDIS_DB_PORT` / `REDIS_DB_PWD` 别名 |
| `FLARUM_REDIS_CACHE_DB` / `QUEUE_DB` / `SESSION_DB` / `SETTINGS_DB` | `1` / `2` / `3` / `4` | 可选：各服务使用的 Redis 数据库编号 |

当前根目录与群晖 compose 已预置 PostgreSQL 与 Redis 配置：PostgreSQL 地址 `192.168.10.38:4321`，只需填写 `FLARUM_DB_NAME`、`FLARUM_DB_USER`、`FLARUM_DB_PASSWORD` 三个字段（可选 `FLARUM_DB_PREFIX`，复用已有库时建议设置如 `flarum_` 避免表名冲突）；Redis 已填写 `REDIS_HOST: 192.168.10.38`、`REDIS_PORT: "6543"`、`REDIS_PASSWORD`。设置 Redis 后容器会自动启动 `php flarum queue:work` 处理队列任务（如 cnsearch 搜索索引同步）。

使用 MySQL/MariaDB 时，直接在 `docker-compose.yml` 中填写 `FLARUM_DB_HOST`、`FLARUM_DB_USER`、`FLARUM_DB_PASSWORD`、`FLARUM_DB_NAME` 即可（Host 非空时自动使用 MySQL 驱动）；容器启动时会等待数据库就绪后再安装或迁移。宿主端口映射在 compose 的 `ports` 中直接修改。

## 数据持久化

| 容器路径 | 内容 | 根目录 compose（bind mount） | 群晖 compose（named volume） |
| --- | --- | --- | --- |
| `/var/www/html/storage` | 运行缓存、日志、会话，以及通过软链接存放的 `config.php` 和 SQLite 数据库 | `./storage` | `flarum-storage` |
| `/var/www/html/public/assets` | 编译后的前端资源、上传的头像/图标、扩展静态资源 | `./public/assets` | `flarum-assets` |
| `/meili_data` | Meilisearch 索引数据 | `meili-data` | `flarum-meilisearch` |

## 升级

```bash
docker compose pull
docker compose up -d
```

容器启动时自动执行数据库迁移；检测到镜像版本变化时自动发布扩展资源并重建缓存，无需手动操作。

## 构建与发布（构建机）

本地构建（不推送远端镜像）：

```bash
docker compose build          # 按 Dockerfile 的 runtime 阶段构建，镜像名与远端一致
docker compose up -d          # 用本地构建的镜像启动
```

构建机目录为 `/opt/flarum`：

- `template/`：`Dockerfile`、`.dockerignore`、`docker/`（覆盖到上游源码上的模板）
- `update.sh`：拉取上游 `flarum/flarum@2.x` 最新提交 → 叠加模板 → 构建 → 推送

```bash
/opt/flarum/update.sh            # 构建并推送 latest / 2.x-<sha> / v<版本>
PUSH=0 /opt/flarum/update.sh     # 只构建不推送
FORCE=1 /opt/flarum/update.sh    # 上游未变化时强制重建
```

推送前需要执行 `docker login ccr.ccs.tencentyun.com`。每次镜像构建都会重新解析 Flarum 2.x 及上述扩展的最新兼容稳定版，因此跟随上游更新只需重新运行 `update.sh`。