<?php

namespace FlarumXhs;

use Flarum\Database\AbstractModel;
use Flarum\Discussion\Discussion;
use Flarum\Discussion\DiscussionRepository;
use Flarum\Foundation\AbstractServiceProvider;
use Flarum\Http\SlugDriverInterface;
use Flarum\User\User;

class IdOnlyDiscussionSlugDriver implements SlugDriverInterface
{
    public function __construct(
        protected DiscussionRepository $discussions
    ) {
    }

    public function toSlug(AbstractModel $instance): string
    {
        return (string) $instance->id;
    }

    public function fromSlug(string $slug, User $actor): AbstractModel
    {
        if (strpos($slug, '-') !== false) {
            $slug = explode('-', $slug, 2)[0];
        }

        return $this->discussions->findOrFail($slug, $actor);
    }
}

class XhsServiceProvider extends AbstractServiceProvider
{
    public function register(): void
    {
        $this->container->extend('flarum.http.slugDrivers', function (array $drivers): array {
            $drivers[Discussion::class]['id_only'] = IdOnlyDiscussionSlugDriver::class;
            return $drivers;
        });
    }
}