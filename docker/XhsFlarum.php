<?php

namespace FlarumXhs;

use Carbon\Carbon;
use Flarum\Database\AbstractModel;
use Flarum\Discussion\Discussion;
use Flarum\Discussion\DiscussionRepository;
use Flarum\Foundation\AbstractServiceProvider;
use Flarum\Http\RequestUtil;
use Flarum\Http\SlugDriverInterface;
use Flarum\Post\Post;
use Flarum\User\User;
use Laminas\Diactoros\Response\EmptyResponse;
use Psr\Http\Message\ResponseInterface;
use Psr\Http\Message\ServerRequestInterface;
use Psr\Http\Server\RequestHandlerInterface;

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

class BackdateDiscussionController implements RequestHandlerInterface
{
    public function handle(ServerRequestInterface $request): ResponseInterface
    {
        RequestUtil::getActor($request)->assertAdmin();

        $body = $request->getParsedBody();
        if (is_string($body)) {
            $body = json_decode($body, true);
        }
        $body = is_array($body) ? $body : [];
        $discussionId = (int) ($body['discussionId'] ?? 0);
        $createdAt = trim((string) ($body['createdAt'] ?? ''));
        if ($discussionId <= 0 || $createdAt === '') {
            return new EmptyResponse(400);
        }

        $when = Carbon::parse($createdAt)->utc();
        $discussion = Discussion::findOrFail($discussionId);
        $discussion->created_at = $when;
        $discussion->last_posted_at = $when;
        $discussion->save();

        if ($discussion->first_post_id) {
            $post = Post::find($discussion->first_post_id);
            if ($post) {
                $post->created_at = $when;
                $post->save();
            }
        }

        return new EmptyResponse(204);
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