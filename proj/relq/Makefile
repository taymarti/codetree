.PHONY: build test bench
build:
	maturin build --release -m crates/relq-live/Cargo.toml -o dist
	maturin build --release -m crates/relq-polars/Cargo.toml -o dist
	pip install --force-reinstall --no-deps dist/*.whl
	pip install -e .
test:
	pytest -q tests
bench:
	python bench/bench.py
jar:
	mkdir -p target/java && javac --release 17 -cp "$$(python -c 'import deephaven_server,os;print(os.path.dirname(deephaven_server.__file__))')/jars/*" -d target/java java/relq/Bridge.java
	jar cf python/relq/jars/relq-bridge.jar -C target/java relq
