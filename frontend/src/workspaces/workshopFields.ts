import type { ArtifactNodeData, ArtifactState } from "../api/artifactApi";
import type { DatasetInfo } from "../api/dataMediaApi";

export const widgetSource = (data: ArtifactNodeData) => data.marketKind ? "" : String(data.datasetOverride || data.workshopDataset || "");

export function mapFields(data: ArtifactNodeData, columns: string[]) {
  const lat = data.latitudeColumn || columns.find(c => /^(lat|latitude)$/i.test(c));
  const lng = data.longitudeColumn || columns.find(c => /^(lon|lng|longitude)$/i.test(c));
  return lat && lng && lat !== lng && columns.includes(lat) && columns.includes(lng) ? { lat, lng } : null;
}

export function checkDashboard(state: ArtifactState, assets: DatasetInfo[]) {
  if (!state.nodes?.length) throw new Error("Add widgets before publishing.");
  for (const { data } of state.nodes) {
    if(data.marketKind){
      if(["risk","position"].includes(String(data.marketKind))&&!/^[a-f0-9]{64}$/.test(String(data.researchVersion)))
        throw new Error("Pin a valid research revision before publishing.");
      if(!["price","sentiment","coverage","forecast","graph","news","risk","position"].includes(String(data.marketKind)))
        throw new Error("Unknown market widget");
      continue;
    }
    if (!["filter", "metric", "object_table", "map", "chart"].includes(data.nodeType))
      throw new Error(data.label + " is unavailable in the published dashboard.");
    const asset = assets.find(a => a.id === widgetSource(data));
    if (!asset) throw new Error("Bind an accessible dataset to " + data.label + " before publishing.");
    if (data.nodeType === "chart" && data.operation && data.operation !== "count" && !asset.columns.includes(data.measureColumn || ""))
      throw new Error("Select a measure for " + data.label + " in Dashboard.");
    if (!asset.count) continue;
    const columns = asset.columns;
    if (data.nodeType === "map" && !mapFields(data, columns))
      throw new Error("Choose distinct latitude and longitude fields for " + data.label + " in Dashboard.");
    if (data.nodeType === "chart" && data.groupColumn && !columns.includes(data.groupColumn))
      throw new Error("Choose a valid grouping field for " + data.label + " in Dashboard.");
  }
}
