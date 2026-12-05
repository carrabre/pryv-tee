# Apple trust material

Apple signing keys and root certificates are runtime inputs and are not
distributed with this repository.

For App Store Server verification:

1. Download the current Apple root certificates from
   <https://www.apple.com/pki/>.
2. Store them in a local directory such as `apple-secrets/root_certs/`.
3. Set `APPLE_ROOT_CERT_DIR` to the mounted runtime path.
4. Store the App Store Connect private key separately and set
   `APPLE_IAP_PRIVATE_KEY_PATH`.

The official App Store Server Library also directs operators to obtain the
root certificates from Apple's PKI page. Review certificate fingerprints
against Apple's published values before enabling the integration. Files placed
under this directory are ignored by Git and excluded from container build
contexts.
