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
    (new Extend\Frontend('forum'))->css(__DIR__.'/xhs-post.less'),
    (new Extend\Formatter())
        ->configure(function (Configurator $configurator) {
            $configurator->BBCodes->addCustom('[video]{URL}[/video]', '<video controls="" preload="metadata" src="{URL}"/>');
            $configurator->BBCodes->addCustom('[xhs]{TEXT}[/xhs]', '<article class="xhs-card">{TEXT}</article>');
            $configurator->BBCodes->addCustom('[xhs_haijiao]{TEXT}[/xhs_haijiao]', '<article class="xhs-card xhs-card--haijiao">{TEXT}</article>');
            $configurator->BBCodes->addCustom('[xhs_t66y]{TEXT}[/xhs_t66y]', '<article class="xhs-card xhs-card--t66y">{TEXT}</article>');
            $configurator->BBCodes->addCustom('[xhs_head]{TEXT}[/xhs_head]', '<header class="xhs-head">{TEXT}</header>');
            $configurator->BBCodes->addCustom('[xhs_avatar]{URL}[/xhs_avatar]', '<img class="xhs-avatar" src="{URL}" alt=""/>');
            $configurator->BBCodes->addCustom('[xhs_initial]{TEXT}[/xhs_initial]', '<span class="xhs-avatar xhs-avatar-initial">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_external]{URL}[/xhs_external]', '<a class="xhs-external" href="{URL}" target="_blank" rel="noopener noreferrer">外部内容 · 在外部网站打开</a>');
            $configurator->BBCodes->addCustom('[xhs_magnets]{TEXT}[/xhs_magnets]', '<section class="xhs-card xhs-magnets"><h3>磁力链接</h3><div class="xhs-magnet-list">{TEXT}</div></section>');
            $configurator->BBCodes->addCustom('[xhs_magnet]{TEXT}[/xhs_magnet]', '<div class="xhs-magnet">{TEXT}</div>');
            $configurator->BBCodes->addCustom('[xhs_author]{TEXT}[/xhs_author]', '<span class="xhs-author">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_time]{TEXT}[/xhs_time]', '<span class="xhs-time">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_source]{URL}[/xhs_source]', '<a class="xhs-source" href="{URL}" target="_blank" rel="noopener noreferrer">查看原文</a>');
            $configurator->BBCodes->addCustom('[xhs_title]{TEXT}[/xhs_title]', '<h2 class="xhs-title">{TEXT}</h2>');
            $configurator->BBCodes->addCustom('[xhs_body]{TEXT}[/xhs_body]', '<div class="xhs-body">{TEXT}</div>');
            $configurator->BBCodes->addCustom('[xhs_gallery]{TEXT}[/xhs_gallery]', '<div class="xhs-gallery">{TEXT}</div>');
            $configurator->BBCodes->addCustom('[xhs_img]{URL}[/xhs_img]', '<img class="xhs-img" src="{URL}" alt=""/>');
            $configurator->BBCodes->addCustom('[xhs_video]{URL}[/xhs_video]', '<video class="xhs-video" controls="" preload="metadata" playsinline="" src="{URL}"/>');
            $configurator->BBCodes->addCustom('[xhs_tags]{TEXT}[/xhs_tags]', '<div class="xhs-tags">{TEXT}</div>');
            $configurator->BBCodes->addCustom('[xhs_tag]{TEXT}[/xhs_tag]', '<span class="xhs-tag">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_footer]{TEXT}[/xhs_footer]', '<footer class="xhs-footer">{TEXT}</footer>');
            $configurator->BBCodes->addCustom('[xhs_likes]{TEXT}[/xhs_likes]', '<span class="xhs-likes">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_comments]{TEXT}[/xhs_comments]', '<span class="xhs-comments">{TEXT}</span>');
        }),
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