# syntax=docker/dockerfile:1

# ---------- PHP 基础层：Apache + 系统依赖 + Flarum 所需 PHP 扩展 ----------
FROM php:8.4-apache AS phpbase

# 说明：Debian 中 libjpeg-turbo 的开发包名为 libjpeg62-turbo-dev
# 国内服务器访问 deb.debian.org 会卡住，构建时切换为华为云 Debian 镜像源
RUN sed -i 's#http://deb.debian.org/debian#https://mirrors.huaweicloud.com/debian#g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::ForceIPv4=true update \
    && apt-get -o Acquire::ForceIPv4=true install -y --no-install-recommends \
        libpng-dev \
        libjpeg62-turbo-dev \
        libfreetype6-dev \
        libwebp-dev \
        libzip-dev \
        libpq-dev \
        unzip \
        git \
        curl \
    && docker-php-ext-configure gd --with-freetype --with-jpeg --with-webp \
    && docker-php-ext-install -j"$(nproc)" \
        gd \
        zip \
        pdo_mysql \
        pdo_pgsql \
        exif \
        bcmath \
    && a2enmod rewrite headers expires \
    && rm -rf /var/lib/apt/lists/*

# ---------- 依赖构建层：解析最新稳定版 Flarum 2.x，并安装语言包与核心扩展 ----------
FROM phpbase AS vendor

COPY --from=composer:2 /usr/bin/composer /usr/bin/composer

WORKDIR /var/www/html

COPY composer.json composer.json

RUN COMPOSER_ALLOW_SUPERUSER=1 composer require \
        "flarum-lang/chinese-simplified:^2.0" \
        "flectar/flarum-fancybox:^3.0" \
        "fof/formatting:^2.0" \
        "liufencn/flarum-mediaembed:^1.0" \
        "stezkoy/flarum-feed2forum:^2.1" \
        "fof/upload:^2.1" \
        "fof/sitemap:^3.3" \
        "fof/anti-spam:^2.0" \
        "fof/oauth:^2.1" \
        "fof/recaptcha:^2.1" \
        "tapao/auto-ai-moderation:^2.1" \
        "gitzaai/cnsearch:^0.2" \
        "fof/redis:^2.1" \
        "ernestdefoe/wardrobe:^1.1" \
        "ernestdefoe/warren:^1.0" \
        "ernestdefoe/skylight:^1.2" \
        "ernestdefoe/hearth:^1.1" \
        --no-interaction \
        --no-progress \
        --prefer-dist \
        --optimize-autoloader

# ---------- 运行层 ----------
FROM phpbase AS runtime

ARG FLARUM_UPSTREAM_SHA=unknown
ENV FLARUM_IMAGE_REV=${FLARUM_UPSTREAM_SHA}

WORKDIR /var/www/html

COPY . .

COPY --from=vendor --chown=www-data:www-data /var/www/html/vendor ./vendor
COPY --from=vendor --chown=www-data:www-data /var/www/html/composer.json ./composer.json
COPY --from=vendor --chown=www-data:www-data /var/www/html/composer.lock ./composer.lock

COPY docker/php.ini /usr/local/etc/php/conf.d/zz-flarum.ini
COPY docker/apache-vhost.conf /etc/apache2/sites-available/000-default.conf
COPY docker/entrypoint.sh /usr/local/bin/flarum-entrypoint
COPY docker/extend.php /var/www/html/extend.php
COPY docker/XhsFlarum.php /var/www/html/XhsFlarum.php
COPY docker/post-extras.less /var/www/html/post-extras.less

RUN chmod +x /usr/local/bin/flarum-entrypoint \
    && printf 'ServerName localhost\n' > /etc/apache2/conf-enabled/servername.conf \
    && mkdir -p \
        storage/cache \
        storage/formatter \
        storage/less \
        storage/locale \
        storage/logs \
        storage/sessions \
        storage/tmp \
        storage/views \
        public/assets \
    && rm -f config.php \
    && ln -s storage/config.php config.php \
    && chown -R www-data:www-data /var/www/html

EXPOSE 80

ENTRYPOINT ["/usr/local/bin/flarum-entrypoint"]
CMD ["apache2-foreground"]