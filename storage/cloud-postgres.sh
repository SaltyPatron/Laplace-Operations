#!/usr/bin/env bash
# Move the original hart-cloud cluster and loop WAL to the one database disk.
# Run as root on hart-cloud. No cluster reset, reformat of an existing disk or VM restart.
set -euo pipefail
[[ $(hostname -s) == hart-cloud && $EUID == 0 ]]
disk=/dev/disk/by-id/google-hart-cloud-data
volume=/dev/vg-cloud/lv-postgres
machine=/etc/laplace/machine.env
wal=/data/pgdata/pg_wal
image=/var/lib/laplace/volumes/lv-wal.img
prior=/data.before-cloud-disk
saved=/var/lib/laplace/before-cloud-disk
psql() { runuser -u postgres -- /usr/local/pgsql/bin/psql -XwAtq -h /tmp -d postgres -v ON_ERROR_STOP=1 "$@"; }
verify() {
    local path
    for path in /data/pgdata "$wal" /data/pgtemp; do
        [[ $(findmnt -no UUID -T "$path") == "$uuid" ]]
    done
    systemctl is-active --quiet pgdata.service
    [[ $(psql -c "show data_directory") == /data/pgdata ]]
    df -hT /data
    psql -c "SELECT datname,pg_database_size(datname) FROM pg_database ORDER BY datname"
}
[[ -b "$disk" && $(lsblk -dnro SERIAL "$disk") == hart-cloud-data ]]
[[ $(blockdev --getsize64 "$disk") == 268435456000 ]]
if mountpoint -q /data; then
    [[ $(pvs --noheadings -o vg_name "$disk" | xargs) == vg-cloud ]]
    uuid=$(blkid -s UUID -o value "$volume")
    verify
    exit 0
fi
[[ ! -e $prior && ! -e $saved && ! -e $volume && ! -L /data ]]
[[ $(findmnt -rn -o TARGET | grep '^/data/') == "$wal" ]]
[[ $(losetup -j "$image" --noheadings -O NAME) == "$(findmnt -nro SOURCE "$wal")" ]]
[[ $(awk -v image="$image" '$1==image {print $2}' /etc/fstab) == "$wal" ]]
grep -Fxq 'LAPLACE_VOLUMES="file lv-wal 16G xfs /data/pgdata/pg_wal"' "$machine"
signatures=$(wipefs -n --noheadings --output TYPE "$disk")
[[ $(lsblk -nr -o TYPE "$disk") == disk && -z $signatures ]]
if blkid -p "$disk"; then exit 1; else [[ $? == 2 ]]; fi
if vgs vg-cloud &>/dev/null; then echo 'Unexpected existing volume group' >&2; exit 1; fi
if ! declare -F laplace_host_lock >/dev/null; then
    source "$(dirname "$0")/../operation-lock.sh"
fi
LAPLACE_LOCKS=/run/lock/laplace
laplace_host_lock exclusive
[[ $(psql -c "show data_directory") == /data/pgdata && $(cat /data/pgdata/PG_VERSION) == 18 ]]
[[ $(psql -c "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()") == 0 ]]
vgcreate vg-cloud "$disk" 8>&-
lvcreate -l 100%FREE -n lv-postgres vg-cloud 8>&-
mkfs.xfs -q "$volume"
uuid=$(blkid -s UUID -o value "$volume")
[[ -n $uuid ]]
install -d -m 700 "$saved" "$saved/stage"
cp -p /etc/fstab "$machine" "$saved/"
mount "$volume" "$saved/stage"
rollback() {
    trap - ERR
    set +e
    systemctl stop pgdata.service
    if mountpoint -q /data; then umount /data || exit 1; fi
    if mountpoint -q "$saved/stage"; then umount "$saved/stage"; fi
    if [[ -d $prior ]]; then
        if [[ -d /data ]]; then rmdir /data || exit 1; fi
        mv -T "$prior" /data || exit 1
    fi
    cp -p "$saved/fstab" /etc/fstab
    cp -p "$saved/machine.env" "$machine"
    systemctl daemon-reload
    mountpoint -q "$wal" || mount "$wal" || exit 1
    systemctl start pgdata.service
    echo "Migration failed. Restored the original mount configuration." >&2
    exit 1
}
set -E
trap rollback ERR
systemctl stop pgdata.service
[[ ! -e /data/pgdata/postmaster.pid ]]
LC_ALL=C /usr/local/pgsql/bin/pg_controldata /data/pgdata | grep -E '^Database cluster state: +shut down$'
# Include the mounted WAL. Compare contents with the server still stopped.
rsync -aHAX --numeric-ids /data/ "$saved/stage/"
rsync -aHAXicn --numeric-ids /data/ "$saved/stage/" > "$saved/compare"
[[ ! -s "$saved/compare" ]]
umount "$saved/stage"
umount "$wal"
mv -T /data "$prior"
install -d /data
awk -v image="$image" '$1!=image' "$saved/fstab" > "$saved/new-fstab"
printf 'UUID=%s  /data  xfs  defaults,nofail  0  2\n' "$uuid" >> "$saved/new-fstab"
install -m 644 "$saved/new-fstab" /etc/fstab
sed -i 's|^LAPLACE_VOLUMES=.*|LAPLACE_VOLUMES="vg-cloud lv-postgres ALL xfs /data"|' "$machine"
systemctl daemon-reload
mount /data
[[ $(findmnt -nro UUID /data) == "$uuid" ]]
systemctl start pgdata.service
for i in {1..60}; do
    if psql -c "SELECT 1" >/dev/null 2>&1; then break; fi
    sleep 1
done
verify
trap - ERR
