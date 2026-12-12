VERSION ?= 0.2.0
BASE_IMAGE ?= vulnharness-base:$(VERSION)
PI_IMAGE ?= vulnharness-pi:$(PI_VERSION)-vh$(VERSION)
OPENCODE_IMAGE ?= vulnharness-opencode:$(OPENCODE_VERSION)-vh$(VERSION)
CODEX_IMAGE ?= vulnharness-codex:$(CODEX_VERSION)-vh$(VERSION)
GROK_IMAGE ?= vulnharness-grok:$(GROK_VERSION)-vh$(VERSION)
BUILD_ARGS ?=

define require_version
$(if $(and $(strip $($(1))),$(filter-out latest,$(strip $($(1))))),,$(error $(1) is required and cannot be 'latest' (example: make $(2) $(1)=$(3); check latest: $(4))))
endef

.PHONY: all base pi opencode codex grok check-all check-pi check-opencode check-codex check-grok

all: check-all base pi opencode codex grok

check-all: check-pi check-opencode check-codex check-grok

check-pi:
	$(call require_version,PI_VERSION,pi,1.10.0,npm view @earendil-works/pi-coding-agent version)

check-opencode:
	$(call require_version,OPENCODE_VERSION,opencode,2.5.1,npm view @opencode/cli version)

check-codex:
	$(call require_version,CODEX_VERSION,codex,0.177.3,npm view @openai/codex version)

check-grok:
	$(call require_version,GROK_VERSION,grok,1.0.106,curl -fsSL https://x.ai/cli/stable)

base:
	docker build $(if $(strip $(NODE_VERSION)),--build-arg NODE_VERSION=$(strip $(NODE_VERSION))) $(if $(strip $(ZMX_VERSION)),--build-arg ZMX_VERSION=$(strip $(ZMX_VERSION))) $(BUILD_ARGS) -t $(BASE_IMAGE) -f images/base/Dockerfile .

pi: check-pi base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg PI_VERSION=$(strip $(PI_VERSION)) $(BUILD_ARGS) -t $(PI_IMAGE) -f images/pi/Dockerfile .

opencode: check-opencode base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg OPENCODE_VERSION=$(strip $(OPENCODE_VERSION)) $(BUILD_ARGS) -t $(OPENCODE_IMAGE) -f images/opencode/Dockerfile .

codex: check-codex base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg CODEX_VERSION=$(strip $(CODEX_VERSION)) $(BUILD_ARGS) -t $(CODEX_IMAGE) -f images/codex/Dockerfile .

grok: check-grok base
	docker build --build-arg BASE_IMAGE=$(BASE_IMAGE) --build-arg GROK_VERSION=$(strip $(GROK_VERSION)) $(BUILD_ARGS) -t $(GROK_IMAGE) -f images/grok/Dockerfile .
