# QEMU's Nitro enclave machine for tests/enclave_boot.py. Fedora signs its packages, and its release repository
# does not change. The QEMU of Amazon Linux and Ubuntu is built without this machine.
FROM docker.io/library/fedora:44@sha256:15da97ed9aa94dd3d92c3925eb89520f6c80e07ea7ee24cba848d1f8b6912b3e AS build
RUN dnf -y --repo=fedora --setopt=install_weak_deps=False install cargo gcc git meson
# QEMU's firmware puts the ramdisk below 2 GB, but ours is larger. AWS's kernel says in its header that any address will do.
RUN git clone -q https://github.com/bonzini/qboot && cd qboot && git checkout -q 8ca302e86d685fa05b16e2b208888243da319941 && \
    sed -i 's/initrd_max = ldl_p(header+0x22c);/initrd_max = lowmem - 1;/' linuxboot.c && ! git diff --quiet && \
    meson setup build && ninja -C build
# Fedora has 0.3.0, which loses what the parent sends before the enclave has accepted the connection.
ADD --checksum=sha256:0652b0cc3b2e4b96b28065b9f1fda87d32446d22240029773efcc5bd3784848b \
    https://static.crates.io/crates/vhost-device-vsock/vhost-device-vsock-0.4.0.crate /vsock.crate
RUN mkdir vsock && tar -xzf vsock.crate -C vsock --strip-components=1 && cd vsock && cargo build -q --release --locked

FROM docker.io/library/fedora:44@sha256:15da97ed9aa94dd3d92c3925eb89520f6c80e07ea7ee24cba848d1f8b6912b3e
RUN dnf -y --repo=fedora --setopt=install_weak_deps=False install qemu-system-x86-core-10.2.2-1.fc44
COPY --from=build /qboot/build/bios.bin /usr/share/qemu/qboot-3g.bin
COPY --from=build /vsock/target/release/vhost-device-vsock /usr/bin/
