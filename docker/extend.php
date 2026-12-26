<?php

/*
 * Redis cache / session / queue / settings cache integration for Flarum (fof/redis).
 *
 * Enabled automatically when a Redis host is configured via environment variables:
 *   REDIS_HOST (or FLARUM_REDIS_HOST / REDIS_DB_HOST)
 *   REDIS_PORT (or FLARUM_REDIS_PORT / REDIS_DB_PORT)       default 6379
 *   REDIS_PASSWORD (or FLARUM_REDIS_PASSWORD / REDIS_DB_PWD) default empty
 *   FLARUM_REDIS_DATABASE                                   default 0
 *   FLARUM_REDIS_CACHE_DB / FLARUM_REDIS_QUEUE_DB /
 *   FLARUM_REDIS_SESSION_DB / FLARUM_REDIS_SETTINGS_DB      default 1 / 2 / 3 / 4
 *
 * When no Redis host is configured, Flarum falls back to its built-in
 * file/database/sync behavior.
 */

require_once __DIR__.'/XhsFlarum.php';

use Flarum\Extend;
use FoF\Redis\Extend\Redis;
use s9e\TextFormatter\Configurator;

$flarumExtenders = [
    (new Extend\ServiceProvider())->register(\FlarumXhs\XhsServiceProvider::class),
    (new Extend\Frontend('forum'))->css(__DIR__.'/post-extras.less'),
    // 通用附加 BBCode：来源链接、视频、底部标签、点赞标记、磁力链接。
    // 元数据值统一放在属性里、正文内容留空：s9e XML 文本内容为空，任何主题的列表/卡片摘要（取纯文本）
    // 都不会带出原文链接、视频标记、标签文字或点赞数。图片使用 Flarum 自带 Markdown 语法。
    (new Extend\Formatter())
        ->configure(function (Configurator $configurator) {
            $configurator->BBCodes->addCustom(
                '[source url={URL}]{URL2}[/source]',
                '<a class="post-source" href="{URL}" target="_blank" rel="noopener noreferrer">查看原文</a>'
            );
            // 复用 flarum-xgplayer 的前端容器结构（.xgplayer-container[data-url][data-poster]）。
            // 扩展自带的 [xgplayer] 定义没有内容占位符，原始标记会残留在 XML 文本中进入摘要；
            // [xplayer] 带空内容占位符，XML 文本内容为空，仅属性保留 url/poster。
            $configurator->BBCodes->addCustom(
                '[xplayer url={URL} poster={URL?}]{TEXT2?}[/xplayer]',
                '<div class="xgplayer-container" data-url="{@url}">'
                . '<xsl:if test="@poster"><xsl:attribute name="data-poster"><xsl:value-of select="@poster"/></xsl:attribute></xsl:if>'
                . '</div>'
            );
            $configurator->BBCodes->addCustom('[tags]{TEXT}[/tags]', '<ul class="post-tags">{TEXT}</ul>');
            $configurator->BBCodes->addCustom(
                '[tag name={TEXT}]{TEXT2?}[/tag]',
                '<li class="post-tag">{@name}</li>'
            );
            $configurator->BBCodes->addCustom(
                '[likes count={TEXT}]{TEXT2?}[/likes]',
                '<span class="post-likes"><i class="icon far fa-thumbs-up" aria-hidden="true"></i><span>{@count}</span></span>'
            );
            $configurator->BBCodes->addCustom('[magnets]{TEXT}[/magnets]', '<section class="post-magnets"><h3>磁力链接</h3><ul class="post-magnets-list">{TEXT}</ul></section>');
            $configurator->BBCodes->addCustom(
                '[magnet url={TEXT}]{TEXT2?}[/magnet]',
                '<li class="post-magnet">{@url}</li>'
            );
        }),
    (new Extend\Routes('api'))
        ->post('/xhs/backdate', 'xhs.backdate', \FlarumXhs\BackdateDiscussionController::class),
    // /api/tags 响应体大（数百 KB）且计算成本高：按 actor 缓存 60s + 浏览器私有缓存 30s（gzip 由 Apache 处理）
    (new Extend\Middleware('api'))->add(\FlarumXhs\ApiTagsCacheMiddleware::class),
];

$flarumRedisEnv = static function (string $names, ?string $default = null): ?string {
    foreach (explode(',', $names) as $name) {
        $value = getenv(trim($name));
        if ($value !== false && $value !== '') {
            return $value;
        }
    }

    return $default;
};

$redisHost = $flarumRedisEnv('FLARUM_REDIS_HOST,REDIS_HOST,REDIS_DB_HOST');

if ($redisHost !== null) {
    $redisConfig = [
        'host' => $redisHost,
        'port' => (int) $flarumRedisEnv('FLARUM_REDIS_PORT,REDIS_PORT,REDIS_DB_PORT', '6379'),
        'password' => $flarumRedisEnv('FLARUM_REDIS_PASSWORD,REDIS_PASSWORD,REDIS_DB_PWD'),
        'database' => (int) $flarumRedisEnv('FLARUM_REDIS_DATABASE,REDIS_DATABASE', '0'),
        'timeout' => (float) $flarumRedisEnv('FLARUM_REDIS_TIMEOUT', '2.0'),
    ];

    $redisPrefix = $flarumRedisEnv('FLARUM_REDIS_PREFIX', '');
    if ($redisPrefix !== null && $redisPrefix !== '') {
        $redisConfig['prefix'] = $redisPrefix;
    }

    $redis = new Redis($redisConfig);

    $redis
        ->useDatabaseWith('cache', (int) $flarumRedisEnv('FLARUM_REDIS_CACHE_DB', '1'))
        ->useDatabaseWith('queue', (int) $flarumRedisEnv('FLARUM_REDIS_QUEUE_DB', '2'))
        ->useDatabaseWith('session', (int) $flarumRedisEnv('FLARUM_REDIS_SESSION_DB', '3'))
        ->useDatabaseWith('settings', (int) $flarumRedisEnv('FLARUM_REDIS_SETTINGS_DB', '4'));

    return array_merge($flarumExtenders, [$redis]);
}

return $flarumExtenders;