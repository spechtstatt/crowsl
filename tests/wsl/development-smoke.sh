#!/usr/bin/env bash
# Opt-in: run INSIDE a disposable, restricted CroWSL instance. Downloads SDKs,
# executes upstream installers/build code, and retains SDKs in its development volume.
set -Eeuo pipefail
[[ ${1:-} == --allow-downloads && $# == 1 ]] || {
  echo 'Usage inside a disposable CroWSL instance: bash development-smoke.sh --allow-downloads' >&2
  exit 2
}
[[ $(id -u) != 0 && ${CROWSL_DEV_HOME:-} == /opt/crowsl-dev && -S /run/crowsl-proxy/proxy.sock &&
   ${HTTPS_PROXY:-} == http://127.0.0.1:3128 ]] || {
  echo 'Requires a running non-root CroWSL instance with the restricted proxy and development image.' >&2
  exit 2
}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p "$CROWSL_DEV_HOME/bin"
fetch() { curl --fail --silent --show-error --location --retry 2 "$1" -o "$2"; }

# C and C++: real compiler/linker and CTest execution, no downloaded dependencies.
mkdir native
cat > native/CMakeLists.txt <<'CMAKE'
cmake_minimum_required(VERSION 3.20)
project(crowsl_smoke LANGUAGES C CXX)
enable_testing()
add_executable(c_smoke main.c)
add_executable(cpp_smoke main.cpp)
add_test(NAME c COMMAND c_smoke)
add_test(NAME cpp COMMAND cpp_smoke)
CMAKE
printf 'int main(void) { return 0; }\n' > native/main.c
printf '#include <string>\nint main() { return std::string("ok") == "ok" ? 0 : 1; }\n' > native/main.cpp
cmake -S native -B native/build -G Ninja
cmake --build native/build
ctest --test-dir native/build --output-on-failure
printf 'PASS  C/C++\n'

# npm registry + TypeScript compilation and execution.
mkdir javascript
(cd javascript
 npm init -y >/dev/null
 npm install --include=dev --save-dev typescript
 printf 'const answer: number = 42; if (answer !== 42) throw Error("bad result");\n' > main.ts
 ./node_modules/.bin/tsc main.ts
 node main.js)
printf 'PASS  JavaScript/TypeScript\n'

# uv standalone Python + PyPI package download + execution in a venv.
uv python install 3.13
uv venv --python 3.13 python-env
uv pip install --python python-env/bin/python packaging==25.0
python-env/bin/python -c 'from packaging.version import Version; assert Version("2") > Version("1")'
printf 'PASS  Python\n'

case "$(uname -m)" in
  x86_64) jarch=x64; garch=amd64 ;;
  aarch64) jarch=aarch64; garch=arm64 ;;
  *) echo 'Only Linux amd64/arm64 SDK checks are supported' >&2; exit 2 ;;
esac

# Temurin JDK + Maven, both with upstream checksums. Tests Java proxy/trust as well.
fetch "https://api.adoptium.net/v3/assets/latest/21/hotspot?architecture=$jarch&image_type=jdk&os=linux&vendor=eclipse" jdk.json
mapfile -t jdk < <(python3 -c 'import json; p=json.load(open("jdk.json"))[0]["binary"]["package"]; print(p["link"]); print(p["checksum"])')
fetch "${jdk[0]}" jdk.tar.gz
printf '%s  jdk.tar.gz\n' "${jdk[1]}" | sha256sum -c -
mkdir -p "$JAVA_HOME"
tar -xzf jdk.tar.gz --strip-components=1 -C "$JAVA_HOME"
crowsl-java-trust
maven_url=https://archive.apache.org/dist/maven/maven-3/3.9.11/binaries/apache-maven-3.9.11-bin.tar.gz
fetch "$maven_url" maven.tar.gz
fetch "$maven_url.sha512" maven.sha512
printf '%s  maven.tar.gz\n' "$(tr -d ' \r\n' < maven.sha512)" | sha512sum -c -
mkdir -p "$CROWSL_DEV_HOME/maven"
tar -xzf maven.tar.gz --strip-components=1 -C "$CROWSL_DEV_HOME/maven"
mkdir -p jvm/src/main/java
cat > jvm/pom.xml <<'POM'
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion><groupId>crowsl</groupId><artifactId>smoke</artifactId><version>1</version>
  <properties><maven.compiler.release>17</maven.compiler.release></properties>
  <build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.14.1</version></plugin></plugins></build>
</project>
POM
printf 'class Main { public static void main(String[] args) { System.out.println("ok"); } }\n' > jvm/src/main/java/Main.java
mvn -B -f jvm/pom.xml package
java -cp jvm/target/classes Main
printf 'PASS  JVM/Maven\n'

fetch https://dot.net/v1/dotnet-install.sh dotnet-install.sh
bash dotnet-install.sh --channel 10.0 --install-dir "$DOTNET_ROOT" --no-path
dotnet new xunit --name DotnetSmoke --output dotnet --no-restore
dotnet test dotnet
printf 'PASS  .NET/NuGet\n'

# Go archive checksum comes from the official release metadata.
fetch 'https://go.dev/dl/?mode=json&include=all' go.json
filename="go1.25.4.linux-$garch.tar.gz"
checksum=$(python3 - "$filename" <<'PY'
import json, sys
print(next(f['sha256'] for release in json.load(open('go.json')) for f in release['files'] if f['filename'] == sys.argv[1]))
PY
)
fetch "https://dl.google.com/go/$filename" go.tar.gz
printf '%s  go.tar.gz\n' "$checksum" | sha256sum -c -
tar -xzf go.tar.gz -C "$CROWSL_DEV_HOME"
mkdir golang
(cd golang
 go mod init example.com/crowsl-smoke
 go get github.com/google/uuid@v1.6.0
 printf 'package main\nimport "github.com/google/uuid"\nfunc main() { _ = uuid.New() }\n' > main.go
 go run .)
printf 'PASS  Go/modules\n'

fetch https://sh.rustup.rs rustup-init.sh
bash rustup-init.sh -y --no-modify-path --profile minimal --default-toolchain stable
cargo new --bin --vcs none rust-smoke
(cd rust-smoke
 cargo add serde_json@1
 printf 'fn main() { assert_eq!(serde_json::json!(42).as_i64(), Some(42)); }\n' > src/main.rs
 cargo test --locked
 cargo run --locked)
printf 'PASS  Rust/crates\n'
printf 'development-persistence\n' > "$CROWSL_DEV_HOME/smoke-persistence.txt"
printf '\nSDK checks complete (seven ecosystems).\n'
printf 'NOT RUN  Security and provider checks (outside SDK scope)\n'
printf '\nCheck persistence after restarting the disposable instance.\n'
printf 'Verify the SDK commands and /opt/crowsl-dev/smoke-persistence.txt.\n'
