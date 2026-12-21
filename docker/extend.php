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
    (new Extend\Frontend('forum'))->css(__DIR__.'/platform-cards.less'),
    (new Extend\Formatter())
        ->configure(function (Configurator $configurator) {
            $configurator->BBCodes->addCustom('[video]{URL}[/video]', '<video controls="" preload="metadata" src="{URL}"/>');

            // 每个平台使用独立前缀的 BBCode 与 CSS 类名（xhs_* / haijiao_* / t66y_*），互不复用。
            $cardPlatforms = ['xhs', 'haijiao', 't66y'];
            $cardTokens = [
                'head' => ['<header class="{class}">{TEXT}</header>', 'TEXT'],
                'avatar' => ['<img class="{class}" src="{URL}" alt=""/>', 'URL'],
                'author' => ['<span class="{class}">{TEXT}</span>', 'TEXT'],
                'time' => ['<span class="{class}">{TEXT}</span>', 'TEXT'],
                'source' => ['<a class="{class}" href="{URL}" target="_blank" rel="noopener noreferrer">查看原文</a>', 'URL'],
                'title' => ['<h2 class="{class}">{TEXT}</h2>', 'TEXT'],
                'body' => ['<div class="{class}">{TEXT}</div>', 'TEXT'],
                'gallery' => ['<div class="{class}">{TEXT}</div>', 'TEXT'],
                'img' => ['<img class="{class}" src="{URL}" alt=""/>', 'URL'],
                'video' => ['<video class="{class}" controls="" preload="metadata" playsinline="" src="{URL}"/>', 'URL'],
                'tags' => ['<div class="{class}">{TEXT}</div>', 'TEXT'],
                'tag' => ['<span class="{class}">{TEXT}</span>', 'TEXT'],
                'footer' => ['<footer class="{class}">{TEXT}</footer>', 'TEXT'],
            ];

            foreach ($cardPlatforms as $prefix) {
                $configurator->BBCodes->addCustom(
                    "[{$prefix}]{TEXT}[/{$prefix}]",
                    '<article class="'.$prefix.'-card">{TEXT}</article>'
                );
                foreach ($cardTokens as $name => [$template, $contentType]) {
                    $className = $prefix.'-'.str_replace('_', '-', $name);
                    $bbcode = '['.$prefix.'_'.$name.']{'.$contentType.'}[/'.$prefix.'_'.$name.']';
                    $configurator->BBCodes->addCustom($bbcode, str_replace('{class}', $className, $template));
                }
            }

            // 平台专属元素
            $configurator->BBCodes->addCustom('[xhs_likes]{TEXT}[/xhs_likes]', '<span class="xhs-likes">{TEXT}</span>');
            $configurator->BBCodes->addCustom('[xhs_comments]{TEXT}[/xhs_comments]', '<span class="xhs-comments">{TEXT}</span>');
            foreach (['haijiao', 't66y'] as $prefix) {
                $configurator->BBCodes->addCustom(
                    "[{$prefix}_initial]{TEXT}[/{$prefix}_initial]",
                    '<span class="'.$prefix.'-avatar '.$prefix.'-avatar-initial">{TEXT}</span>'
                );
                $configurator->BBCodes->addCustom(
                    "[{$prefix}_external]{URL}[/{$prefix}_external]",
                    '<a class="'.$prefix.'-external" href="{URL}" target="_blank" rel="noopener noreferrer">外部内容 · 在外部网站打开</a>'
                );
            }
            $configurator->BBCodes->addCustom('[t66y_magnets]{TEXT}[/t66y_magnets]', '<section class="t66y-card t66y-magnets"><h3>磁力链接</h3><div class="t66y-magnet-list">{TEXT}</div></section>');
            $configurator->BBCodes->addCustom('[t66y_magnet]{TEXT}[/t66y_magnet]', '<div class="t66y-magnet">{TEXT}</div>');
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