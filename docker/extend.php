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
    (new Extend\Frontend('forum'))->css(__DIR__.'/post-cards.less'),
    (new Extend\Formatter())
        ->configure(function (Configurator $configurator) {
            $configurator->BBCodes->addCustom('[video]{URL}[/video]', '<video controls="" preload="metadata" src="{URL}"/>');

            // BBCode 名称按平台独立（xhs_* / haijiao_* / t66y_*），但模板只输出语义结构，
            // 统一使用 .post-card* 语义钩子 + data-platform；外观由主题 CSS 变量决定。
            $cardPlatforms = ['xhs', 'haijiao', 't66y'];
            $cardTokens = [
                'head' => ['<header class="post-card-header">{TEXT}</header>', 'TEXT'],
                'avatar' => ['<img class="post-card-avatar" src="{URL}" alt=""/>', 'URL'],
                'author' => ['<span class="post-card-author">{TEXT}</span>', 'TEXT'],
                'time' => ['<time class="post-card-time">{TEXT}</time>', 'TEXT'],
                'source' => ['<a class="post-card-source" href="{URL}" target="_blank" rel="noopener noreferrer">查看原文</a>', 'URL'],
                'title' => ['<h2 class="post-card-title">{TEXT}</h2>', 'TEXT'],
                'body' => ['<div class="post-card-body">{TEXT}</div>', 'TEXT'],
                'gallery' => ['<div class="post-card-gallery">{TEXT}</div>', 'TEXT'],
                'img' => ['<img class="post-card-image" src="{URL}" alt=""/>', 'URL'],
                'tags' => ['<ul class="post-card-tags">{TEXT}</ul>', 'TEXT'],
                'tag' => ['<li class="post-card-tag">{TEXT}</li>', 'TEXT'],
                'footer' => ['<footer class="post-card-footer">{TEXT}</footer>', 'TEXT'],
            ];

            foreach ($cardPlatforms as $prefix) {
                $configurator->BBCodes->addCustom(
                    "[{$prefix}]{TEXT}[/{$prefix}]",
                    '<article class="post-card" data-platform="'.$prefix.'">{TEXT}</article>'
                );
                foreach ($cardTokens as $name => [$template, $contentType]) {
                    $bbcode = '['.$prefix.'_'.$name.']{'.$contentType.'}[/'.$prefix.'_'.$name.']';
                    $configurator->BBCodes->addCustom($bbcode, $template);
                }
                // 视频：poster 属性承载封面（未播放时显示），没有封面时写成 poster= 留空
                $configurator->BBCodes->addCustom(
                    "[{$prefix}_video poster={URL}]{URL2}[/{$prefix}_video]",
                    '<video class="post-card-video" controls="" preload="metadata" playsinline="" src="{URL2}" poster="{URL}"/>'
                );
            }

            // 平台专属元素
            $configurator->BBCodes->addCustom('[xhs_likes]{TEXT}[/xhs_likes]', '<span class="post-card-likes">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_comments]{TEXT}[/xhs_comments]', '<span class="post-card-comments">{TEXT}</span>');
            foreach (['haijiao', 't66y'] as $prefix) {
                $configurator->BBCodes->addCustom(
                    "[{$prefix}_initial]{TEXT}[/{$prefix}_initial]",
                    '<span class="post-card-avatar post-card-avatar--initial">{TEXT}</span>'
                );
                $configurator->BBCodes->addCustom(
                    "[{$prefix}_external]{URL}[/{$prefix}_external]",
                    '<a class="post-card-external" href="{URL}" target="_blank" rel="noopener noreferrer">外部内容 · 在外部网站打开</a>'
                );
            }
            $configurator->BBCodes->addCustom('[t66y_magnets]{TEXT}[/t66y_magnets]', '<section class="post-card post-card-magnets"><h3>磁力链接</h3><ul class="post-card-magnet-list">{TEXT}</ul></section>');
            $configurator->BBCodes->addCustom('[t66y_magnet]{TEXT}[/t66y_magnet]', '<li class="post-card-magnet">{TEXT}</li>');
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