#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# Lukas daily family digest (Etap 5). Sends the day summary to each family caregiver.
docker exec lukas-cp python -c "import admin; admin.send_all_digests()"
