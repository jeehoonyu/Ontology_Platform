import type { LucideIcon } from "lucide-react";
import {
  Boxes,
  BrainCircuit,
  ChartColumn,
  Database,
  FileInput,
  FileSearch,
  LayoutDashboard,
  LifeBuoy,
  ListChecks,
  Map as MapIcon,
  Merge,
  Network,
  Package,
  Scale,
  ScanSearch,
  Settings,
  Sheet,
  ShieldCheck,
  Siren,
  Sparkles,
  Waypoints,
  Workflow,
  Zap,
} from "lucide-react";
import registry from "../apps.json";

/**
 * The app registry (GOAL_FOUNDATIONS A9), typed. Every app names a category the registry
 * lists and an icon this file maps (GOAL_HOME H6a): typed against these interfaces, an app
 * with no category or no icon fails `tsc`, and `oms/test_workspace_registry.py` holds each
 * category to the list and each icon to `APP_ICONS`.
 */
export interface AppCategory {
  id: string;
  label: string;
}

export interface AppEntry {
  id: string;
  label: string;
  description: string;
  category: string;
  icon: string;
  /** The href that asks the app to create something; only on an app that reads one. */
  create?: string;
}

/** A page the shell draws that is not a launcher app (GOAL_HOME H3, H4): the search page, and Home. */
export interface ShellView {
  id: string;
  label: string;
}

export const APP_CATEGORIES: AppCategory[] = registry.categories;
export const APPS: AppEntry[] = registry.apps;
/** Never listed with the apps (the launcher, the palette, the narrow menu's directory) and never a recent; Home has its own sidebar row. */
export const SHELL_VIEWS: ShellView[] = registry.views;
/** Views a fixed sidebar row opens (GOAL_HOME H7): never repeated in the APPLICATIONS section. */
export const ROW_VIEWS = new Set(["ontology"]);
/** The APPLICATIONS section's apps under the current one (GOAL_HOME H7) when the person has starred none (H13). */
export const DEFAULT_APPS: AppEntry[] = registry.default_apps
  .map((id) => APPS.find((app) => app.id === id))
  .filter((app): app is AppEntry => app !== undefined);

/** Imported by name, so the bundle carries these and not lucide's whole set. */
export const APP_ICONS: Record<string, LucideIcon> = {
  Boxes,
  BrainCircuit,
  ChartColumn,
  Database,
  FileInput,
  FileSearch,
  LayoutDashboard,
  LifeBuoy,
  ListChecks,
  Map: MapIcon,
  Merge,
  Network,
  Package,
  Scale,
  ScanSearch,
  Settings,
  Sheet,
  ShieldCheck,
  Siren,
  Sparkles,
  Waypoints,
  Workflow,
  Zap,
};

const CATEGORY_LABEL = new Map(APP_CATEGORIES.map((category) => [category.id, category.label]));

export function categoryLabel(app: AppEntry): string {
  return CATEGORY_LABEL.get(app.category) ?? app.category;
}

/** The apps whose name, description or category holds the text: the palette's rule, Quicksearch's Apps chip and the launcher's search. */
export function appsMatching(text: string): AppEntry[] {
  const query = text.trim().toLowerCase();
  return APPS.filter((app) => `${app.label} ${app.description} ${categoryLabel(app)}`.toLowerCase().includes(query));
}
