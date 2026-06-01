FROM public.ecr.aws/docker/library/python:3.11-slim

# Install system dependencies
RUN apt-get update && apt-get install -y \
    curl \
    tmux \
    build-essential \
    cmake \
    git \
    libjson-c-dev \
    libwebsockets-dev \
    libuv1-dev \
    zlib1g-dev \
    ca-certificates \
    libicu-dev \
    && rm -rf /var/lib/apt/lists/*

# Install ttyd (web terminal)
RUN git clone --depth=1 https://github.com/tsl0922/ttyd.git /tmp/ttyd \
    && cd /tmp/ttyd && mkdir build && cd build \
    && cmake .. && make && make install \
    && rm -rf /tmp/ttyd

WORKDIR /app

# Copy sldl binary (Soulseek download client — needs to be provided)
COPY sldl /usr/local/bin/sldl
RUN chmod +x /usr/local/bin/sldl

# Copy the app
COPY s2s_cli.py .
RUN pip install rich

# Entrypoint: tmux session with auto-restart + ttyd web terminal
RUN echo '#!/bin/bash\n\
export TERM=xterm-256color\n\
tmux has-session -t s2s 2>/dev/null\n\
if [ $? != 0 ]; then\n\
  tmux new-session -d -s s2s\n\
  tmux send-keys -t s2s "while true; do python3 /app/s2s_cli.py; echo \"\nScript stopped. Restarting in 5s...\"; sleep 5; done" C-m\n\
fi\n\
ttyd -p 7681 -W tmux attach -t s2s' > /app/entrypoint.sh \
    && chmod +x /app/entrypoint.sh

EXPOSE 7681
ENTRYPOINT ["/app/entrypoint.sh"]
