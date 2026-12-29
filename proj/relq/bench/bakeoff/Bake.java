import io.deephaven.engine.updategraph.impl.EventDrivenUpdateGraph; import io.deephaven.engine.table.Table; import io.deephaven.engine.util.TableTools; import io.deephaven.stream.TablePublisher;
import java.nio.*; import java.nio.file.*; import java.util.*;
public class Bake {
  static long[] d; static int split, n;
  static Table tab(int a, int b, int kind) { int c = 0; for (int i = a; i < b; i++) if (d[i*5] == kind) c++; if (c == 0) return null;
    long[] s = new long[c], t = new long[c], v = new long[c], id = new long[c]; c = 0;
    for (int i = a; i < b; i++) if (d[i*5] == kind) { s[c] = d[i*5+1]; t[c] = d[i*5+2]; v[c] = d[i*5+3]; id[c++] = d[i*5+4]; }
    return TableTools.newTable(TableTools.longCol("sym", s), TableTools.longCol("ts", t), TableTools.longCol("val", v), TableTools.longCol("id", id)); }
  public static double[] run(EventDrivenUpdateGraph g, TablePublisher q, TablePublisher t, String f) throws Exception {
    LongBuffer b = ByteBuffer.wrap(Files.readAllBytes(Paths.get(f))).order(ByteOrder.LITTLE_ENDIAN).asLongBuffer(); d = new long[b.remaining()]; b.get(d); n = d.length / 5;
    for (split = 0; d[split*5] != 9; split++); 
    long s0 = System.nanoTime(); for (int i = 0; i < split; i += 100000) step(g, q, t, tab(i, Math.min(split, i+100000), 0), tab(i, Math.min(split, i+100000), 1));
    double load = split / ((System.nanoTime() - s0) / 1e9);
    int p = split + 1; long[] l = new long[20000]; int m = 0; long bud = System.nanoTime();
    for (int i = 0; i < 20000; i++) { Table a = tab(p+i, p+i+1, 0), c = tab(p+i, p+i+1, 1); long s = System.nanoTime(); step(g, q, t, a, c); l[m++] = System.nanoTime() - s; if (System.nanoTime() - bud > 90e9) break; }
    double thr = -1; if (m == 20000) { p += 20000; s0 = System.nanoTime(); for (int i = p; i < n; i += 1000) step(g, q, t, tab(i, i+1000, 0), tab(i, i+1000, 1)); thr = (n - p) / ((System.nanoTime() - s0) / 1e9); }
    l = Arrays.copyOf(l, m); Arrays.sort(l); return new double[]{load, l[m/2]/1e3, l[(int)(m*.99)]/1e3, l[m-1]/1e3, thr, m}; }
  static void step(EventDrivenUpdateGraph g, TablePublisher q, TablePublisher t, Table a, Table c) { if (a != null) q.add(a); if (c != null) t.add(c); g.requestRefresh(); }
}
