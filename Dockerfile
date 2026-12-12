# ╔══════════════════════════════════════════════════════════════╗
# ║  打印中心 - 全合一镜像                                      ║
# ║  包含: CUPS (打印) + SANE (扫描) + Node.js (Web)            ║
# ║  ARM: ipp-usb + sane-airscan 替代 brscan4                  ║
# ║  USB 只透传一次，CUPS 和 SANE 在容器内共享，不冲突          ║
# ╚══════════════════════════════════════════════════════════════╝

# ── 构建阶段：编译 Node.js 应用 ─────────────────────────────
FROM node:22-bookworm-slim AS builder

WORKDIR /app
COPY package*.json ./
RUN npm ci --registry=https://registry.npmmirror.com

COPY . .
RUN npm run build && npm test

# ── 生产阶段：最终镜像 ──────────────────────────────────────
FROM debian:bookworm-slim AS production

# ---------- 系统依赖 ----------
RUN apt-get update && apt-get install -y --no-install-recommends \
    # CUPS 打印服务
    cups \
    cups-bsd \
    cups-client \
    cups-filters \
    cups-ipp-utils \
    # Dedicated DNS-SD advertiser (no host D-Bus/Avahi socket required)
    python3 \
    python3-zeroconf \
    tini \
    # brlaser: 开源 Brother 激光打印机驱动（支持 DCP-1618W）
    printer-driver-brlaser \
    # SANE 扫描框架
    sane \
    sane-utils \
    libsane \
    # ipp-usb + sane-airscan：ARM 上替代 brscan4 的扫描方案
    ipp-usb \
    sane-airscan \
    # USB 工具
    usbutils \
    libusb-1.0-0 \
    # LibreOffice (Office 文档转 PDF)
    libreoffice-writer-nogui \
    libreoffice-calc-nogui \
    # 工具
    wget \
    curl \
    ca-certificates \
    ghostscript \
    # 运行时
    procps \
  && rm -rf /var/lib/apt/lists/*

# ---------- Node.js 22 ----------
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
  && apt-get install -y --no-install-recommends nodejs \
  && rm -rf /var/lib/apt/lists/*

# ---------- Brother brscan4 SANE 后端 ----------
# brscan4 仅提供 x86_64 二进制
# AMD64: 直接安装
# ARM64: 通过 qemu-user-static 运行 x86_64 的 scanimage + brscan4
ARG TARGETARCH
RUN if [ "$TARGETARCH" = "amd64" ]; then \
      wget -q -O /tmp/brscan4.deb \
        "https://download.brother.com/welcome/dlf105200/brscan4-0.4.11-1.amd64.deb" \
      && dpkg -i /tmp/brscan4.deb \
      && rm /tmp/brscan4.deb; \
    else \
      echo "ARM detected, installing qemu-user-static + x86_64 brscan4..." \
      && apt-get update \
      && apt-get install -y --no-install-recommends qemu-user-static \
      && dpkg --add-architecture amd64 \
      && apt-get update \
      && apt-get install -y --no-install-recommends \
           libsane1:amd64 \
           sane-utils:amd64 \
           libusb-1.0-0:amd64 \
      && wget -q -O /tmp/brscan4.deb \
           "https://download.brother.com/welcome/dlf105200/brscan4-0.4.11-1.amd64.deb" \
      && dpkg --force-architecture -i /tmp/brscan4.deb \
      && rm /tmp/brscan4.deb \
      && rm -rf /var/lib/apt/lists/* \
      && echo "brscan4 (x86_64 via QEMU) installed"; \
    fi

# ---------- CUPS 权限 ----------
# 允许在容器内不需要认证操作打印机
RUN usermod -aG lp root \
  && usermod -aG lpadmin root \
  && mkdir -p /opt/print-center/cups-defaults \
  && cp /etc/cups/cups-files.conf /opt/print-center/cups-defaults/

# ---------- 复制 Node.js 应用 ----------
WORKDIR /app

# 只复制生产依赖
COPY package*.json ./
RUN npm ci --omit=dev --registry=https://registry.npmmirror.com \
  && npm cache clean --force

# 复制构建产物
COPY --from=builder /app/dist ./dist

# 数据目录
RUN mkdir -p /app/data/uploads /app/data/scans

# ---------- 入口脚本 ----------
COPY runtime/ /opt/print-center/
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh /opt/print-center/healthcheck.sh

EXPOSE 3000 631
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=3 CMD /opt/print-center/healthcheck.sh
ENTRYPOINT ["/usr/bin/tini", "--"]

ARG GIT_SHA=dev
ENV APP_VERSION=${GIT_SHA}
ENV NODE_ENV=production
ENV PORT=3000
ENV DATA_DIR=/app/data
ENV CUPS_SERVER=http://localhost:631
ENV PRINTER_NAME=Brother_DCP-1618W
ENV MOCK_MODE=false

CMD ["/docker-entrypoint.sh"]
