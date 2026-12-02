# =============================================================================
# TLS trust store
# =============================================================================

# Homebrew/OpenSSL-based tools (curl, wget, ...) ship their own CA bundle and
# ignore roots enrolled in the system trust store. Point them at the system
# bundle on Linux so every OpenSSL-based tool sees the same anchors as the
# system curl. macOS keeps the platform default: system curl uses
# SecureTransport and Homebrew tools read the Homebrew bundle.
if [[ "$OSTYPE" == linux* ]]; then
  local _ca_bundle
  for _ca_bundle in /etc/ssl/certs/ca-certificates.crt \
                    /etc/pki/tls/certs/ca-bundle.crt \
                    /etc/ssl/cert.pem; do
    if [[ -r "$_ca_bundle" ]]; then
      export SSL_CERT_FILE="${SSL_CERT_FILE:-$_ca_bundle}"
      export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-$_ca_bundle}"
      break
    fi
  done
  unset _ca_bundle
fi
