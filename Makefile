DJANGO = /opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py
.PHONY: up demo user sync test down check

up:
	python3 development/make_demo_repo.py
ifneq ($(strip $(BUILD_CA_FILE)),)
	docker build --build-arg PYTHON_VERSION --build-arg SHELLY_BRANCHING --build-arg NETBOX_VERSION --build-arg BRANCHING_VERSION --secret "id=build_ca,src=$(BUILD_CA_FILE)" -t netbox-shelly:local .
	docker compose up --no-build -d --wait
else
	docker compose up --build -d --wait
endif

demo:
	python3 development/make_demo_repo.py
	docker compose exec netbox $(DJANGO) shelly_demo

user:
	docker compose exec netbox $(DJANGO) createsuperuser

sync:
	docker compose exec netbox $(DJANGO) shelly_reconcile

check:
	docker compose config --quiet
	docker compose exec netbox $(DJANGO) makemigrations --check --dry-run netbox_shelly

test:
	docker compose exec netbox $(DJANGO) test netbox_shelly.tests --noinput --keepdb

down:
	docker compose down
