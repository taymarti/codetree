# Engines compared before the live engine was written. results.log has what this printed then.
# Once before: cargo build --release in b_live, b_dbsp and b_dd, and compile Bake.java against the jars of
# deephaven_server into bake.jar in this folder.
cd "$(dirname "$0")"
N=5000000
for s in unif skew; do
 for q in agg del asof; do b_live/target/release/b_live $q $N $s; done
 for q in agg del asof roll; do timeout 240 b_dbsp/target/release/b_dbsp $q $N $s | grep RES || echo "RES dbsp $q $s TIMEOUT/FAIL"; done
 for q in agg del; do timeout 240 b_dd/target/release/b_dd $q $N $s; done
 for q in agg asof roll; do T=$(b_live/target/release/dump $q $N $s); timeout 400 python3 dh.py $q $s $T 2>&1 | grep -E "^RES" || echo "RES deephvn $q $s TIMEOUT/FAIL"; done
done
for q in asof roll; do timeout 240 b_dd/target/release/b_dd $q 200000 unif || echo "RES diffflow $q 200k TIMEOUT"; done
echo ALLDONE
