#!/bin/sh
# Requires stable Rust (cargo) and CPython 3.12 with venv and pip.
# Set STREAMREDACT_TEST_PYTHON to select an interpreter other than python3.12.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

(
    cd "$root"
    cargo test --locked --release -p streamredact
    cargo test --locked --release -p streamredact-python --lib
)

"${STREAMREDACT_TEST_PYTHON:-python3.12}" -I -m venv "$stage/venv"
python="$stage/venv/bin/python"
cd "$stage"
PIP_CONFIG_FILE=/dev/null "$python" -I -m pip --isolated --require-virtualenv install \
    --config-settings=maturin.build-args=--locked \
    "$root/examples/private-policy" "$root/bindings/python[litellm,substrate,gateway,signed-approval]" 'litellm[proxy]==1.113.0'
STREAMREDACT_TEST_NATIVE_HOOK=1 "$root/scripts/check-installed-scenarios.sh" "$python"
"$root/scripts/check-python-first-run.sh" "$python"
"$python" -I "$root/integration/optional/test_json_stream.py" -v
"$python" -I "$root/integration/optional/test_egress.py" -v
# xds-protos in the proxy environment can overwrite the OTLP protobuf modules.
"$python" -I -m venv "$stage/gateway"
gateway="$stage/gateway/bin/python"
PIP_CONFIG_FILE=/dev/null "$gateway" -I -m pip --isolated --require-virtualenv install \
    --config-settings=maturin.build-args=--locked "$root/bindings/python[gateway,telemetry]"
"$gateway" -I "$root/integration/optional/test_operations.py" -v
"$python" -I "$root/integration/optional/test_interceptors.py" -v
"$python" -I "$root/integration/optional/test_finance.py" -v
"$python" -I "$root/benchmarks/policy_cost.py" --samples 5 > "$stage/cost.csv"
test "$(wc -l < "$stage/cost.csv")" -eq 31
"$python" -I "$root/integration/optional/test_dense_masking.py" -v
"$python" -E -s "$root/integration/optional/test_native_hook.py" -v
"$python" -I "$root/integration/optional/test_substrate.py" -v
PIP_CONFIG_FILE=/dev/null "$python" -I -m pip --isolated --require-virtualenv install 'openai==3.74.1' 'anthropic==2.23.0'
"$python" -I -m pip check
LITELLM_LOCAL_MODEL_COST_MAP=True "$python" -I "$root/integration/optional/test_litellm_clients.py" -v
if [ "${STREAMREDACT_TEST_KAGENT:-0}" = 1 ]; then
    "$root/scripts/check-kagent-runtime.sh" "$python"
fi
if [ "${STREAMREDACT_TEST_MEDIA:-0}" = 1 ]; then
    "$python" -I -m pip install -r "$root/examples/media/requirements.txt"
    sh "$root/scripts/check-media.sh" "$python"
fi
if [ "${STREAMREDACT_TEST_CONTEXTFORGE:-0}" = 1 ]; then
    # LiteLLM 1.113.0 and CPEX 0.1.4 have incompatible rich constraints.
    "$python" -I -m venv "$stage/cpex"
    forge="$stage/cpex/bin/python"
    "$forge" -I -m pip install --config-settings=maturin.build-args=--locked "$root/bindings/python[contextforge]"
    "$forge" -I -m pip check
    "$forge" -I "$root/integration/optional/test_contextforge.py" -v
fi
