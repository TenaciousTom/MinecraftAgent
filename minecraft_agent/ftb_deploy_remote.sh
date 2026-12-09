set -Eeuo pipefail
umask 077

MODE=__MODE__
SERVER_ROOT=__SERVER_ROOT__
BACKUP_ROOT=__BACKUP_ROOT__
UPDATE_ROOT=__UPDATE_ROOT__
SERVICE=__SERVICE__
VERSION=__VERSION__
VERSION_ID=__VERSION_ID__
SHA256=__SHA256__
ARCHITECTURE=__ARCHITECTURE__
INSTALLER_SIZE=__INSTALLER_SIZE__
SERVER_PORT=__SERVER_PORT__
TRANSACTION_ID=__TRANSACTION_ID__
TXN_DIR="$UPDATE_ROOT/ftb-evolution-2/$TRANSACTION_ID"
STAGE_DIR="$TXN_DIR/new-install"
OLD_ROOT="$TXN_DIR/previous-install"
FAILED_ROOT="$TXN_DIR/failed-install-$(date -u +%s%N)"
INSTALLER="$TXN_DIR/installer.staged"
BACKUP_FILE="$BACKUP_ROOT/rollback-$TRANSACTION_ID.tar"
STATE_FILE="$TXN_DIR/state"
LOCK_FILE="$UPDATE_ROOT/.ftb-evolution-2.lock"
COMMITTED=0
ROLLING_BACK=0

fail() {
    printf 'ftb_error=%s\n' "$1" >&2
    exit 40
}

verify_rollback_backup() {
    local expected_hash actual_hash
    [ -f "$BACKUP_FILE" ] && [ ! -L "$BACKUP_FILE" ] || return 1
    [ -f "$TXN_DIR/backup.sha256" ] && [ ! -L "$TXN_DIR/backup.sha256" ] || return 1
    expected_hash="$(awk 'NR == 1 {print $1}' "$TXN_DIR/backup.sha256")"
    [[ "$expected_hash" =~ ^[a-f0-9]{64}$ ]] || return 1
    actual_hash="$(sha256sum -- "$BACKUP_FILE" | awk '{print $1}')"
    [ "$actual_hash" = "$expected_hash" ] || return 1
    tar -tf "$BACKUP_FILE" >/dev/null || return 1
}

validate_transaction_directory() {
    [ -d "$TXN_DIR" ] && [ ! -L "$TXN_DIR" ] || fail transaction_directory_missing_or_unsafe
    [ "$(realpath -e -- "$TXN_DIR")" = "$TXN_DIR" ] || fail transaction_path_not_canonical
    [ -f "$STATE_FILE" ] && [ ! -L "$STATE_FILE" ] || fail transaction_state_missing_or_unsafe
    [ -f "$TXN_DIR/candidate" ] && [ ! -L "$TXN_DIR/candidate" ] || fail transaction_candidate_missing_or_unsafe
}

write_state() {
    printf '%s\n' "$1" > "$STATE_FILE.tmp"
    mv -f -- "$STATE_FILE.tmp" "$STATE_FILE"
    printf 'transaction_state=%s\n' "$1"
}

service_is_active() {
    /usr/bin/systemctl is-active --quiet "$SERVICE"
}

server_is_healthy() {
    service_is_active || return 1
    /usr/bin/ss -H -ltn "sport = :$SERVER_PORT" 2>/dev/null | /usr/bin/grep -q .
}

wait_for_health() {
    local remaining=180
    while [ "$remaining" -gt 0 ]; do
        if server_is_healthy; then
            return 0
        fi
        sleep 5
        remaining=$((remaining - 5))
    done
    return 1
}

restore_previous_install() {
    local current_state="${1:-unknown}"
    ROLLING_BACK=1
    write_state rollback_started
    sudo -n /usr/bin/systemctl stop "$SERVICE" || return 1
    local wait=30
    while service_is_active && [ "$wait" -gt 0 ]; do
        sleep 1
        wait=$((wait - 1))
    done
    service_is_active && return 1

    if [ -e "$OLD_ROOT" ]; then
        [ -d "$OLD_ROOT" ] && [ ! -L "$OLD_ROOT" ] || return 1
        [ "$(realpath -e -- "$OLD_ROOT")" = "$OLD_ROOT" ] || return 1
        if [ -e "$SERVER_ROOT" ]; then
            [ ! -e "$FAILED_ROOT" ] || return 1
            mv -- "$SERVER_ROOT" "$FAILED_ROOT" || return 1
        fi
        mv -- "$OLD_ROOT" "$SERVER_ROOT" || return 1
    elif [ ! -e "$SERVER_ROOT" ] || [ "$current_state" = "old_root_moved" ] || [ "$current_state" = "new_root_promoted" ] || [ "$current_state" = "health_check" ] || [ "$current_state" = "rollback_started" ] || [ "$current_state" = "rollback_failed" ]; then
        if [ ! -s "$BACKUP_FILE" ]; then
            return 1
        fi
        if [ -e "$SERVER_ROOT" ]; then
            [ ! -e "$FAILED_ROOT" ] || return 1
            mv -- "$SERVER_ROOT" "$FAILED_ROOT" || return 1
        fi
        verify_rollback_backup || return 1
        local restore_root="$TXN_DIR/archive-restore"
        [ ! -e "$restore_root" ] || return 1
        mkdir -m 700 -- "$restore_root" || return 1
        tar --acls --xattrs --numeric-owner -xpf "$BACKUP_FILE" -C "$restore_root" || return 1
        local archived_name
        archived_name="$(basename -- "$SERVER_ROOT")"
        [ -d "$restore_root/$archived_name" ] || return 1
        mv -- "$restore_root/$archived_name" "$SERVER_ROOT" || return 1
    fi

    sudo -n /usr/bin/systemctl start "$SERVICE" || return 1
    wait_for_health || return 1
    write_state rolled_back
    printf 'rollback_verified=true\n'
    return 0
}

on_exit() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    if [ "$COMMITTED" -eq 1 ] || [ "$MODE" != "deploy" ] || [ "$ROLLING_BACK" -eq 1 ]; then
        exit "$exit_status"
    fi
    local current_state=unknown
    if [ -f "$STATE_FILE" ]; then
        current_state="$(cat "$STATE_FILE")"
    fi
    printf 'deployment_state=failed\n' >&2
    if restore_previous_install "$current_state"; then
        printf 'rollback_state=verified\n' >&2
    else
        write_state rollback_failed || true
        printf 'rollback_state=failed\n' >&2
    fi
    exit "$exit_status"
}

validate_paths() {
    [[ "$SERVER_ROOT" =~ ^/home(/[A-Za-z0-9._-]+)+$ ]] || fail unsafe_server_root
    [[ "$BACKUP_ROOT" =~ ^/home(/[A-Za-z0-9._-]+)+$ ]] || fail unsafe_backup_root
    [[ "$UPDATE_ROOT" =~ ^/home(/[A-Za-z0-9._-]+)+$ ]] || fail unsafe_update_root
    [[ "$SERVICE" =~ ^[A-Za-z0-9][A-Za-z0-9_.@:-]*\.service$ ]] || fail unsafe_service_unit
    [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][A-Za-z0-9.-]+)?$ ]] || fail unsafe_version
    [[ "$VERSION_ID" =~ ^[1-9][0-9]{0,9}$ ]] || fail unsafe_version_id
    [[ "$SHA256" =~ ^[a-f0-9]{64}$ ]] || fail unsafe_sha256
    [[ "$SERVER_PORT" =~ ^[0-9]{1,5}$ ]] || fail unsafe_server_port
    [ "$SERVER_PORT" -ge 1 ] && [ "$SERVER_PORT" -le 65535 ] || fail unsafe_server_port
    [[ "$TRANSACTION_ID" =~ ^ftb2-${VERSION_ID}-${SHA256:0:12}-[0-9]{8}T[0-9]{6}Z$ ]] || fail unsafe_transaction_id
    case "$ARCHITECTURE:$(uname -m)" in
        x86_64:x86_64|aarch64:aarch64|aarch64:arm64) ;;
        *) fail installer_architecture_mismatch ;;
    esac

    case "$SERVER_ROOT/" in "$BACKUP_ROOT/"*|"$UPDATE_ROOT/"*) fail overlapping_roots ;; esac
    case "$BACKUP_ROOT/" in "$SERVER_ROOT/"*|"$UPDATE_ROOT/"*) fail overlapping_roots ;; esac
    case "$UPDATE_ROOT/" in "$SERVER_ROOT/"*|"$BACKUP_ROOT/"*) fail overlapping_roots ;; esac
    local server_parent real_server_parent real_server real_backup real_update intended_update pack_root
    server_parent="$(dirname -- "$SERVER_ROOT")"
    real_server_parent="$(realpath -e -- "$server_parent")" || fail server_parent_missing
    [ "$real_server_parent" = "$server_parent" ] || fail server_parent_symlink_or_noncanonical
    [ ! -L "$SERVER_ROOT" ] || fail server_root_symlink_or_noncanonical
    if [ -e "$SERVER_ROOT" ]; then
        real_server="$(realpath -e -- "$SERVER_ROOT")" || fail server_root_missing
        [ "$real_server" = "$SERVER_ROOT" ] || fail server_root_symlink_or_noncanonical
    elif [ "$MODE" = recover ]; then
        real_server="$SERVER_ROOT"
    else
        fail server_root_missing
    fi
    real_backup="$(realpath -e -- "$BACKUP_ROOT")" || fail backup_root_missing
    intended_update="$(realpath -m -- "$UPDATE_ROOT")" || fail update_root_unavailable
    [ "$intended_update" = "$UPDATE_ROOT" ] || fail update_root_symlink_or_noncanonical
    pack_root="$UPDATE_ROOT/ftb-evolution-2"
    [ ! -L "$pack_root" ] || fail transaction_parent_is_symlink
    mkdir -p -- "$pack_root" || fail update_root_unavailable
    real_update="$(realpath -e -- "$UPDATE_ROOT")" || fail update_root_unavailable
    [ "$real_backup" = "$BACKUP_ROOT" ] || fail backup_root_symlink_or_noncanonical
    [ "$real_update" = "$UPDATE_ROOT" ] || fail update_root_symlink_or_noncanonical
    [ "$(realpath -e -- "$pack_root")" = "$pack_root" ] || fail transaction_parent_not_canonical
    case "$SERVER_ROOT/" in "$BACKUP_ROOT/"*|"$UPDATE_ROOT/"*) fail overlapping_roots ;; esac
    case "$BACKUP_ROOT/" in "$SERVER_ROOT/"*|"$UPDATE_ROOT/"*) fail overlapping_roots ;; esac
    case "$UPDATE_ROOT/" in "$SERVER_ROOT/"*|"$BACKUP_ROOT/"*) fail overlapping_roots ;; esac
    [ "$(stat -c %d -- "$(dirname -- "$SERVER_ROOT")")" = "$(stat -c %d -- "$UPDATE_ROOT")" ] || fail update_root_must_share_server_filesystem
    [ -w "$server_parent" ] || fail server_root_permissions
    if [ -e "$SERVER_ROOT" ]; then
        [ -d "$SERVER_ROOT" ] || fail server_root_not_directory
    elif [ "$MODE" != recover ]; then
        fail server_root_missing
    fi
    [ -w "$BACKUP_ROOT" ] && [ -w "$UPDATE_ROOT" ] || fail update_or_backup_permissions
    local ssh_uid root_uid service_user service_uid
    ssh_uid="$(id -u)"
    [ "$(stat -c %u -- "$BACKUP_ROOT")" = "$ssh_uid" ] || fail backup_root_not_owned_by_ssh_user
    [ "$(stat -c %u -- "$UPDATE_ROOT")" = "$ssh_uid" ] || fail update_root_not_owned_by_ssh_user
    /usr/bin/systemctl cat "$SERVICE" >/dev/null 2>&1 || fail service_unit_unavailable
    service_user="$(/usr/bin/systemctl show --property=User --value "$SERVICE")"
    [ -n "$service_user" ] || service_user=root
    service_uid="$(id -u "$service_user")" || fail service_user_unavailable
    [ "$ssh_uid" = "$service_uid" ] || fail ssh_and_service_user_must_own_server
    if [ -e "$SERVER_ROOT" ]; then
        root_uid="$(stat -c %u -- "$SERVER_ROOT")"
        [ "$ssh_uid" = "$root_uid" ] || fail ssh_and_service_user_must_own_server
        [ -z "$(find "$SERVER_ROOT" ! -readable -print -quit)" ] || fail server_tree_not_readable
        [ -z "$(find "$SERVER_ROOT" -type l -print -quit)" ] || fail server_tree_contains_symlink
        [ -z "$(find "$SERVER_ROOT" ! -type f ! -type d -print -quit)" ] || fail server_tree_contains_special_file
        [ -z "$(find "$SERVER_ROOT" ! -uid "$ssh_uid" -print -quit)" ] || fail server_tree_has_foreign_ownership
    fi
    sudo -n -l /usr/bin/systemctl stop "$SERVICE" >/dev/null 2>&1 || fail sudo_stop_not_authorized
    sudo -n -l /usr/bin/systemctl start "$SERVICE" >/dev/null 2>&1 || fail sudo_start_not_authorized
    for tool in /usr/bin/systemctl /usr/bin/sha256sum /usr/bin/tar /usr/bin/df /usr/bin/du /usr/bin/stat /usr/bin/realpath /usr/bin/ss /usr/bin/grep /usr/bin/find /usr/bin/cp /usr/bin/mv /usr/bin/timeout /usr/bin/flock; do
        [ -x "$tool" ] || fail "required_tool_missing"
    done
}

check_preservation_sources() {
    local level_name line_count
    line_count="$(/usr/bin/grep -c '^level-name=' "$SERVER_ROOT/server.properties" || true)"
    [ "$line_count" = 1 ] || fail server_properties_level_name_missing_or_ambiguous
    level_name="$(/usr/bin/sed -n 's/^level-name=//p' "$SERVER_ROOT/server.properties")"
    [[ "$level_name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || fail unsafe_world_name
    [ "$level_name" != "." ] && [ "$level_name" != ".." ] || fail unsafe_world_name
    local names=(world world_nether world_the_end "$level_name" "${level_name}_nether" "${level_name}_the_end" server.properties eula.txt user_jvm_args.txt whitelist.json ops.json banned-ips.json banned-players.json usercache.json)
    declare -A seen_names=()
    local name path
    for name in "${names[@]}"; do
        [ -z "${seen_names[$name]+x}" ] || continue
        seen_names[$name]=1
        path="$SERVER_ROOT/$name"
        [ -e "$path" ] || continue
        [ ! -L "$path" ] || fail preserved_path_is_symlink
        [ -f "$path" ] || [ -d "$path" ] || fail preserved_path_has_unsupported_type
        if [ -d "$path" ]; then
            [ -z "$(/usr/bin/find "$path" -type l -print -quit)" ] || fail preserved_tree_contains_symlink
            [ -z "$(/usr/bin/find "$path" ! -type f ! -type d -print -quit)" ] || fail preserved_tree_contains_special_file
        fi
    done
}

run_preflight() {
    validate_paths
    check_preservation_sources
    server_is_healthy || fail server_not_healthy_before_update
    local used_kb backup_free_kb install_free_kb installer_kb backup_need_kb install_need_kb backup_device install_device
    used_kb="$(du -sk -- "$SERVER_ROOT" | awk 'NR==1 {print $1}')"
    backup_free_kb="$(df -Pk -- "$BACKUP_ROOT" | awk 'END {print $4}')"
    install_free_kb="$(df -Pk -- "$UPDATE_ROOT" | awk 'END {print $4}')"
    [[ "$used_kb" =~ ^[0-9]+$ && "$backup_free_kb" =~ ^[0-9]+$ && "$install_free_kb" =~ ^[0-9]+$ ]] || fail disk_capacity_unavailable
    installer_kb=$((INSTALLER_SIZE / 1024 + 1))
    backup_need_kb=$((used_kb + 1048576))
    install_need_kb=$((used_kb * 3 + installer_kb + 1048576))
    [ "$backup_free_kb" -ge "$backup_need_kb" ] || fail insufficient_backup_disk_space
    backup_device="$(stat -c %d -- "$BACKUP_ROOT")"
    install_device="$(stat -c %d -- "$UPDATE_ROOT")"
    if [ "$backup_device" = "$install_device" ]; then
        [ "$install_free_kb" -ge "$((backup_need_kb + install_need_kb))" ] || fail insufficient_combined_disk_space
    else
        [ "$install_free_kb" -ge "$install_need_kb" ] || fail insufficient_update_disk_space
    fi
    [ ! -e "$TXN_DIR" ] || fail transaction_already_exists_recover_first
    mkdir -m 700 -- "$TXN_DIR" || fail cannot_create_transaction_directory
    printf 'version=%s\nversion_id=%s\nsha256=%s\n' "$VERSION" "$VERSION_ID" "$SHA256" > "$TXN_DIR/candidate"
    chmod 600 "$TXN_DIR/candidate"
    printf 'preflight_ok=true\n'
    printf 'estimated_server_kb=%s\nrequired_update_free_kb=%s\nrequired_backup_free_kb=%s\n' "$used_kb" "$install_need_kb" "$backup_need_kb"
    printf 'transaction_id=%s\n' "$TRANSACTION_ID"
    write_state prepared
}

run_deploy() {
    validate_paths
    local expected candidate_sum level_name name source target
    validate_transaction_directory
    [ "$(cat "$TXN_DIR/candidate")" = "$(printf 'version=%s\nversion_id=%s\nsha256=%s' "$VERSION" "$VERSION_ID" "$SHA256")" ] || fail transaction_candidate_mismatch
    [ "$(cat "$STATE_FILE")" = prepared ] || fail transaction_not_in_prepared_state
    [ -f "$INSTALLER" ] && [ ! -L "$INSTALLER" ] || fail staged_installer_missing
    [ "$(stat -c %s -- "$INSTALLER")" = "$INSTALLER_SIZE" ] || fail staged_installer_size_mismatch
    candidate_sum="$(sha256sum -- "$INSTALLER" | awk '{print $1}')"
    [ "$candidate_sum" = "$SHA256" ] || fail transferred_installer_hash_mismatch
    [ ! -L "$LOCK_FILE" ] || fail update_lock_is_symlink
    exec 9>"$LOCK_FILE"
    flock -n 9 || fail another_update_transaction_is_running
    trap on_exit EXIT
    trap 'exit 130' HUP INT TERM
    check_preservation_sources
    service_is_active || fail service_not_active_before_update
    sudo -n /usr/bin/systemctl stop "$SERVICE" || fail service_stop_failed
    local wait=30
    while service_is_active && [ "$wait" -gt 0 ]; do
        sleep 1
        wait=$((wait - 1))
    done
    service_is_active && fail service_did_not_stop
    write_state service_stopped

    [ ! -e "$BACKUP_FILE" ] && [ ! -L "$BACKUP_FILE" ] || fail rollback_backup_already_exists
    tar --acls --xattrs --numeric-owner -cpf "$BACKUP_FILE" -C "$(dirname -- "$SERVER_ROOT")" "$(basename -- "$SERVER_ROOT")" || fail rollback_backup_creation_failed
    tar -tf "$BACKUP_FILE" >/dev/null || fail rollback_backup_validation_failed
    [ -s "$BACKUP_FILE" ] || fail rollback_backup_empty
    (cd "$BACKUP_ROOT" && sha256sum "rollback-$TRANSACTION_ID.tar" > "$TXN_DIR/backup.sha256")
    printf '%s\n' "$BACKUP_FILE" > "$TXN_DIR/backup.path"
    write_state rollback_backup_verified

    mkdir -m 700 -- "$STAGE_DIR"
    chmod 700 -- "$INSTALLER"
    write_state installer_running
    timeout 1800 "$INSTALLER" -pack 135 -version "$VERSION_ID" -dir "$STAGE_DIR" -auto -validate || fail official_installer_failed
    [ -x "$STAGE_DIR/run.sh" ] || fail installer_output_missing_run_script
    [ -d "$STAGE_DIR/mods" ] && [ -d "$STAGE_DIR/config" ] && [ -d "$STAGE_DIR/libraries" ] || fail installer_output_incomplete
    [ -f "$STAGE_DIR/server.properties" ] || fail installer_output_missing_server_properties
    [ -z "$(find "$STAGE_DIR" -type l -print -quit)" ] || fail installer_output_contains_symlinks
    write_state installer_validated

    mkdir -m 700 -- "$TXN_DIR/upstream-defaults"
    for name in server.properties eula.txt user_jvm_args.txt; do
        source="$STAGE_DIR/$name"
        [ -f "$source" ] && [ ! -L "$source" ] || continue
        cp -a -- "$source" "$TXN_DIR/upstream-defaults/$name"
    done

    line_count="$(grep -c '^level-name=' "$SERVER_ROOT/server.properties" || true)"
    [ "$line_count" = 1 ] || fail server_properties_level_name_missing_or_ambiguous
    level_name="$(sed -n 's/^level-name=//p' "$SERVER_ROOT/server.properties")"
    names=(world world_nether world_the_end "$level_name" "${level_name}_nether" "${level_name}_the_end" server.properties eula.txt user_jvm_args.txt whitelist.json ops.json banned-ips.json banned-players.json usercache.json)
    declare -A seen_names=()
    for name in "${names[@]}"; do
        [ -z "${seen_names[$name]+x}" ] || continue
        seen_names[$name]=1
        source="$SERVER_ROOT/$name"
        target="$STAGE_DIR/$name"
        [ -e "$source" ] || continue
        if [ -d "$source" ]; then
            [ ! -e "$target" ] || fail installer_world_target_already_exists
            cp -a -- "$source" "$target"
        else
            [ -f "$source" ] && [ ! -L "$source" ] || fail preserved_file_changed_type
            [ ! -L "$target" ] || fail installer_preserved_target_is_symlink
            cp -a -- "$source" "$target"
        fi
    done
    write_state preserved_user_data

    [ ! -e "$OLD_ROOT" ] && [ ! -L "$OLD_ROOT" ] || fail previous_install_path_already_exists
    write_state ready_to_promote
    mv -- "$SERVER_ROOT" "$OLD_ROOT"
    write_state old_root_moved
    mv -- "$STAGE_DIR" "$SERVER_ROOT"
    write_state new_root_promoted
    printf '{"pack_id":135,"version":"%s","version_id":%s,"installer_sha256":"%s","installed_at_utc":"%s","transaction_id":"%s"}\n' \
        "$VERSION" "$VERSION_ID" "$SHA256" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$TRANSACTION_ID" \
        > "$SERVER_ROOT/.minecraftagent-ftb-version.json"
    chmod 600 "$SERVER_ROOT/.minecraftagent-ftb-version.json"
    write_state health_check
    sudo -n /usr/bin/systemctl start "$SERVICE" || fail updated_service_start_failed
    if ! wait_for_health; then
        fail updated_service_health_check_failed
    fi
    write_state complete
    COMMITTED=1
    printf 'deployment_success=true\ninstalled_version=%s\ninstalled_version_id=%s\n' "$VERSION" "$VERSION_ID"
    printf 'rollback_backup=%s\nprevious_install_retained=%s\n' "$BACKUP_FILE" "$OLD_ROOT"
}

run_recovery() {
    validate_paths
    [ ! -L "$LOCK_FILE" ] || fail update_lock_is_symlink
    exec 9>"$LOCK_FILE"
    flock -n 9 || fail another_update_transaction_is_running
    validate_transaction_directory
    [ "$(cat "$TXN_DIR/candidate")" = "$(printf 'version=%s\nversion_id=%s\nsha256=%s' "$VERSION" "$VERSION_ID" "$SHA256")" ] || fail recovery_candidate_mismatch
    local current_state
    current_state="$(cat "$STATE_FILE")"
    case "$current_state" in
        complete) fail transaction_already_completed ;;
        rolled_back) printf 'recovery_success=true\nrollback_state=already_verified\n'; return ;;
        prepared|service_stopped|rollback_backup_verified|installer_running|installer_validated|preserved_user_data|ready_to_promote|old_root_moved|new_root_promoted|health_check|rollback_started|rollback_failed) ;;
        *) fail transaction_state_unrecognized ;;
    esac
    if [ -e "$OLD_ROOT" ]; then
        [ -d "$OLD_ROOT" ] && [ ! -L "$OLD_ROOT" ] || fail previous_install_path_unsafe
        [ "$(realpath -e -- "$OLD_ROOT")" = "$OLD_ROOT" ] || fail previous_install_path_not_canonical
        [ -z "$(find "$OLD_ROOT" -type l -print -quit)" ] || fail previous_install_contains_symlink
        [ -z "$(find "$OLD_ROOT" ! -type f ! -type d -print -quit)" ] || fail previous_install_contains_special_file
    elif [[ "$current_state" =~ ^(old_root_moved|new_root_promoted|health_check|rollback_started|rollback_failed)$ ]]; then
        verify_rollback_backup || fail rollback_backup_missing_or_corrupt
        local backup_kb update_free_kb
        backup_kb="$(du -sk -- "$BACKUP_FILE" | awk 'NR == 1 {print $1}')"
        update_free_kb="$(df -Pk -- "$UPDATE_ROOT" | awk 'END {print $4}')"
        [[ "$backup_kb" =~ ^[0-9]+$ && "$update_free_kb" =~ ^[0-9]+$ ]] || fail recovery_disk_capacity_unavailable
        [ "$update_free_kb" -ge "$((backup_kb + 1048576))" ] || fail insufficient_recovery_disk_space
    fi
    trap on_exit EXIT
    trap 'exit 130' HUP INT TERM
    if restore_previous_install "$current_state"; then
        COMMITTED=1
        printf 'recovery_success=true\nrollback_state=verified\ntransaction_id=%s\n' "$TRANSACTION_ID"
    else
        write_state rollback_failed
        fail rollback_restore_or_health_check_failed
    fi
}

case "$MODE" in
    preflight) run_preflight ;;
    deploy) run_deploy ;;
    recover) run_recovery ;;
    *) fail unsupported_mode ;;
esac
