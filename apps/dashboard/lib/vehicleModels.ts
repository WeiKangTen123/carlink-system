/** The 3D map's model files, and which one a case page draws first.
 *
 * Kept apart from components/VehicleBlueprint3D.tsx (three.js, loaded only
 * when the map is shown) so the model's download can start before three.js
 * has arrived, without pulling three.js into the page's first scripts
 * (QA-G12-5): the case page's server code names the case's model in a
 * preload (app/reports/[id]/page.tsx), and the map's wrapper
 * (DamageMapPanel's MapStage) does the same for the model it is about to
 * draw.
 *
 * Pure data and functions with a type-only import of the api types, so Node
 * (built-in type stripping) can load it: scripts/check-speed-fixes.mjs.
 */
import type { ReportData } from "./api";
import { detectBodyType, type VehicleArchetype } from "./vehicleZones";

// Geometry-only, meshopt-compressed copies of the original models (about
// 67MB -> 4.8MB for all five; see scripts/optimize-vehicle-models.mjs).
// drei's useGLTF turns the meshopt decoder on by default. /assets/* is
// served `immutable`, so a changed model needs a new file name (bump the
// .vN), never an in-place replacement -- browsers that cached the old URL
// would keep using the old file.
export const MODEL_PATHS: Record<VehicleArchetype, string> = {
  suv: "/assets/vehicles/suv.v2.glb",
  sedan: "/assets/vehicles/sedan.v2.glb",
  van: "/assets/vehicles/van.v2.glb",
  mpv: "/assets/vehicles/mpv.v2.glb",
  hatchback: "/assets/vehicles/hatchback.v2.glb",
};

/** The model a filed case's 3D map draws when the page opens: the same
 * choice as the page itself makes -- StudioApp's vehicle name ("make model",
 * else the free-text vehicle details) and DamageDetectionTab's
 * detectBodyType(vehicleName, vehicle_info.body_type); check-speed-fixes.mjs
 * fails if either of those changes. Anything unknown draws the sedan. */
export function caseModelPath(data: Pick<ReportData, "vehicle_info" | "vehicle_details"> | null | undefined): string {
  const v = data?.vehicle_info;
  const vehicleName = [v?.make, v?.model].filter(Boolean).join(" ") || data?.vehicle_details || "";
  return MODEL_PATHS[detectBodyType(vehicleName, v?.body_type)] || MODEL_PATHS.sedan;
}
