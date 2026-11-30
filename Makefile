VERSION ?= 0.2.0
BASE_IMAGE ?= vulnharness-base:$(VERSION)
PI_IMAGE ?= vulnharness-pi:$(VERSION)
OPENCODE_IMAGE ?= vulnharness-opencode:$(VERSION)
CODEX_IMAGE ?= vulnharness-codex:$(VERSION)

.PHONY: all base pi opencode codex

all: base pi opencode codex

base:
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) -t $(BASE_IMAGE) -f images/base/Dockerfile .

pi: base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) -t $(PI_IMAGE) -f images/pi/Dockerfile .

opencode: base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) -t $(OPENCODE_IMAGE) -f images/opencode/Dockerfile .

codex: base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) -t $(CODEX_IMAGE) -f images/codex/Dockerfile .
