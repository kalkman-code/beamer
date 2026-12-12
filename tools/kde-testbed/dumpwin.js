for (const w of workspace.windowList()) {
  const g = w.frameGeometry;
  print("WIN|" + w.caption + "|" + w.resourceClass + "|" + Math.round(g.x) + "," + Math.round(g.y) + "," + Math.round(g.width) + "," + Math.round(g.height) + "|" + (w.normalWindow ? "normal" : "other"));
}
print("WIN|END");
