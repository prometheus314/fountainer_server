// SPDX-License-Identifier: Apache-2.0
// Copyright (c) 2026 Melowsyne Unipessoal Lda

workspace "Fountainer Server" "C4 model of the Fountainer server (derived from the code)." {

    model {
        admin = person "Administrator" "Operates and monitors the devices through the admin web UI."
        technician = person "Service technician" "Services a device on site with the maintenance client."

        device = softwareSystem "Fountainer device" "ESP32-S3 pump controller (firmware in the sister repo)." "External,Hardware"
        maintenance = softwareSystem "Maintenance client" "local_maintenance_client.py: connects directly to the local WSS server of the device." "External"

        fs = softwareSystem "Fountainer Server" "Device server for the WebSocket protocol v2.2: authentication, telemetry, control, OTA." {

            docker = container "Docker container" "Runtime environment (docker-compose.yml, image python:3.12-slim); starts run_server.py." "Docker" "External"

            wss = container "WSS device server" "server.app + fountain_proto: handshake, HMAC auth (scope=control), dispatch, log/history pollers." "Python, websockets 12" {
                app = component "server.app" "FountainAppServer: wires up protocol, OTA, telemetry shadow, control API and pollers." "Python"
                ota = component "server.ota" "FirmwareStore: scans FIRMWARE_UPDATES, version from file name, size/crc32/sha256." "Python"
                proto_server = component "fountain_proto.server" "FountainServer: WebSocket endpoint /ws, bearer check, heartbeat watchdog." "Python"
                session = component "fountain_proto.session" "DeviceSession: handshake, signing/verification, request/response correlation." "Python"
                auth = component "fountain_proto.auth" "HMAC-SHA256 over the canonical body, anti-replay." "Python"
                envelope = component "fountain_proto.envelope" "Builds wire messages from body and envelope fields." "Python"
                catalog = component "fountain_proto.catalog" "Datapoint catalog (type, access, limits)." "Python"
                devices = component "fountain_proto.devices" "DeviceRegistry: device_id -> bearer token, HMAC keys (kid), ota_hold." "Python"
                st = component "fountain_proto.script_transfer" "Chunking/CRC for script_put/script_get." "Python"
            }
            fw = container "HTTPS firmware server" "server.http_firmware: serves the *.bin files for the OTA download (optional TLS/mTLS)." "Python, http.server" {
                httpfw = component "server.http_firmware" "FirmwareHTTPServer: static file serving from FIRMWARE_UPDATES in its own thread." "Python"
            }
            web = container "Admin web" "server.web: login, dashboard, REST API for the RPC buttons (/api/...)." "Python, aiohttp" {
                webc = component "server.web" "AdminWeb: login middleware, pages, /api/devices, /api/command, /api/dp_write, ..." "Python"
            }

            reg = container "devices.json" "Device registry (bearer token, HMAC keys per kid)." "JSON file" "Database"
            logs = container "DEVICE_LOGS" "Pulled device logs, JSONL per device_id/boot_id." "Directory" "Database"
            fwdir = container "FIRMWARE_UPDATES" "OTA images (*.bin), version in the file name." "Directory" "Database"
        }

        // System context
        admin -> fs "Uses admin UI" "HTTP :8010"
        device -> fs "Connects, telemetry, OTA" "WSS :8443 (mTLS + HMAC), HTTPS :8080"
        technician -> maintenance "Uses"
        maintenance -> device "Maintenance access" "WSS :4443 (mTLS + HMAC)"

        // Containers
        admin -> web "Uses" "HTTP :8010"
        device -> wss "hello/ota_check/dp_report/log_batch ..." "WSS :8443 (mTLS + HMAC)"
        device -> fw "Downloads firmware image" "HTTPS :8080 (mTLS)"
        web -> wss "Calls control API (command, dp_write, dp_read, script_*)" "in-process"
        wss -> reg "Reads at startup"
        wss -> logs "Writes device logs"
        wss -> fwdir "Reads images, computes checksums"
        fw -> fwdir "Reads *.bin"
        docker -> wss "Starts"
        docker -> fw "Starts"
        docker -> web "Starts"

        // Components
        webc -> app "Control API, device shadow"
        app -> proto_server "Registers callbacks, sends RPCs"
        app -> ota "Selects update for ota_check"
        app -> httpfw "Starts download server"
        app -> logs "Writes JSONL"
        app -> catalog "Labels/plausibility"
        proto_server -> devices "Checks bearer token"
        proto_server -> session "Creates one per connection"
        session -> auth "Signs/verifies"
        session -> envelope "Builds messages"
        session -> st "Script chunks"
        devices -> reg "Loads"
        ota -> fwdir "Scans"
        httpfw -> fwdir "Serves"
        device -> proto_server "WSS /ws" "mTLS + HMAC"
        device -> httpfw "GET /<file>.bin" "HTTPS"
        admin -> webc "Browser" "HTTP :8010"
    }

    views {
        systemContext fs "SystemContext" {
            include *
            include technician maintenance
            autolayout lr
            description "System context: administrator, Fountainer devices, service technician with maintenance client and the Fountainer server."
        }

        container fs "Container" {
            include *
            autolayout lr
            description "Containers of the Fountainer server: device server, firmware server, admin web and file stores in the Docker container."
        }

        component wss "Components" {
            include *
            include webc httpfw
            autolayout lr
            description "Components of the server: application layer (server/*) on top of the protocol framework fountain_proto."
        }

        styles {
            element "Person" {
                background #08427b
                color #ffffff
                shape Person
            }
            element "Software System" {
                background #1168bd
                color #ffffff
            }
            element "Container" {
                background #438dd5
                color #ffffff
            }
            element "Component" {
                background #85bbf0
                color #000000
            }
            element "External" {
                background #999999
                color #ffffff
            }
            element "Database" {
                shape Cylinder
            }
            element "Hardware" {
                background #6b6b6b
                color #ffffff
            }
        }
    }
}
