FROM ubuntu:24.04 AS base

# Only the noVNC browser assets are used at runtime. Extract the signed Ubuntu
# package without installing its Node.js/Pillow documentation/build dependencies.
FROM base AS novnc-assets
WORKDIR /novnc-package
RUN apt-get update && apt-get download novnc && \
    dpkg-deb --extract novnc_*.deb /novnc-assets

FROM base AS runtime

ARG TARGETARCH
ARG APP_UID=1000
ARG APP_GID=1000
ARG SOURCE=https://github.com/s-t-e-f-a-n/BillCollector

# Leave TZ to runtime configuration; the daemon defaults to UTC when absent.
ENV HOME="/home/billcollector" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# Set the directory for the application
WORKDIR /apps

# Set environment variables
ENV PLAYWRIGHT_BROWSERS_PATH=/apps/browser

# Install Python3 (the image builds for linux/amd64 only)
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN if [[ "${TARGETARCH:-amd64}" != "amd64" ]]; then \
        echo "BillCollector image builds for linux/amd64 only" >&2; exit 1; \
    fi && apt-get update && apt-get install -y --no-install-recommends python3 python3-pip

# Install the Python dependencies and the browser BEFORE the application
# code: BuildKit reuses every layer whose inputs and stage environment are
# unchanged, so a code-only deploy re-runs only the final app COPY + chown
# (seconds) instead of the network-bound pip/playwright steps. The image
# LABEL (which carries the per-tag VERSION) is likewise kept at the end of
# the file, so a tag change invalidates only that final metadata layer.
COPY apps/requirements.txt .
RUN pip3 install -r requirements.txt --break-system-packages
RUN python3 -m playwright install --with-deps chromium ffmpeg

# Install dependencies (the per-run display stack: Xvfb virtual screens +
# x11vnc + websockify/noVNC live view + xclip for the manual session's
# clipboard credential assist, and git for recipe auto-commits)
RUN apt-get update && apt-get install -y --no-install-recommends \
    apt libapt-pkg6.0t64 libc-bin libc6 \
    login passwd \
    fonts-liberation fonts-dejavu-core fonts-dejavu-mono git \
    libbrotli1 libcares2 libpcre2-8-0 zlib1g \
    libasound2t64 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 \
    libcairo2 libcups2 libdbus-1-3 libdrm2 libegl1 libgbm1 libglib2.0-0 \
    libgtk-3-0 libnspr4 libnss3 libpango-1.0-0 libx11-6 libx11-xcb1 libxcb1 \
    libxcomposite1 libxdamage1 libxext6 libxfixes3 libxrandr2 libxshmfence1 \
    xvfb x11vnc websockify xclip \
    fonts-noto-color-emoji fonts-unifont libfontconfig libfreetype6 \
    xfonts-cyrillic xfonts-scalable fonts-ipafont-gothic fonts-wqy-zenhei \
    fonts-tlwg-loma-otf fonts-ubuntu \
    && rm -rf /var/lib/apt/lists/*

# Serve the same Ubuntu noVNC client through the existing websockify process.
COPY --from=novnc-assets /novnc-assets/usr/share/novnc /usr/share/novnc
COPY --from=novnc-assets /novnc-assets/usr/share/doc/novnc/copyright /usr/share/doc/novnc/copyright

# Install Google Chrome (the Playwright "chrome" channel). Bot-challenged
# portals (e.g. freenet's Cloudflare) flag the bundled Chromium build; a
# genuine Chrome binary passes. Opt-in at runtime via BC_BROWSER_CHANNEL=chrome
# (see README). Its own cached layer so a Chrome update invalidates only this
# step, never the pip/playwright/app layers above.
RUN apt-get update && apt-get install -y --no-install-recommends wget ca-certificates \
    && wget -qO /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y /tmp/google-chrome.deb \
    && rm -f /tmp/google-chrome.deb && rm -rf /var/lib/apt/lists/*

# Validate installed dependencies before removing build-only Python installers.
# Keep runtime libraries and headed/debug browser support intact.
RUN python3 -m pip check && apt-get purge -y python3-pip python3-wheel

# Install the application
COPY --chown=${APP_UID}:${APP_GID} apps/. .

# Create the download folder and the app user's home, then hand ownership of
# the whole /apps tree (app code, browser, downloads) and $HOME to the
# non-root app user
RUN mkdir -p /apps/Downloads "$HOME" && chown -R ${APP_UID}:${APP_GID} /apps "$HOME"
# The adapter is trusted executable application code. Normalize its mode even
# when the build context was created with a group-writable umask.
RUN find /apps/recipes_playwright -type f -name 'bourse_direct_adapter.py' \
    -exec chmod go-w {} +

# Run as the non-root app user (numeric, no user account needed)
USER ${APP_UID}:${APP_GID}

# Expose the download folder as a volume
VOLUME ["/apps/Downloads"]

# Re-declared after the final COPY/chown/USER (the same =dev default) so a
# per-commit value invalidates only this trailing metadata layer, never the
# pip/playwright/app layers (BuildKit cache reuse; see "Docker Layer Cache
# Reuse" in the README). The UI version chip reads this env var at startup.
ARG VERSION=dev
ENV BILLCOLLECTOR_VERSION="${VERSION}"

# Image metadata. Kept after the final COPY/chown/USER so a per-tag VERSION
# build arg invalidates only this layer, never the pip/playwright/app layers
# (BuildKit cache reuse).
LABEL org.opencontainers.image.title="BillCollector" \
    org.opencontainers.image.description="Collect documents from web portals using Playwright recipes" \
    org.opencontainers.image.source="${SOURCE}" \
    org.opencontainers.image.version="${VERSION}" \
    org.opencontainers.image.licenses="MIT"

# Entry point
CMD ["/bin/bash"]
