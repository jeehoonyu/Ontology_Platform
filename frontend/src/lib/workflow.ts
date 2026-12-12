import { useSyncExternalStore } from "react";

/**
 * Moves each time this page changes the asset reliability scenario's workflow (GOAL_HOME H12): a run
 * in the walkthrough, a Command Center action, a decision in Ops' Approvals. Each surface on screen
 * asks again when it moves past what it has seen; a surface that moved it marks the new value seen,
 * so it does not ask twice after its own action.
 */
let generation = 0;
const listeners = new Set<() => void>();

export function noteWorkflowChanged(): number {
  generation += 1;
  listeners.forEach((listener) => listener());
  return generation;
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};

export const useWorkflowGeneration = () => useSyncExternalStore(subscribe, () => generation);

/**
 * The walkthrough's step in flight, if any. It is the page's, not the panel's: a panel closed and
 * opened again while a run is in flight still waits for it, and runs nothing else meanwhile.
 */
let running = "";
const runners = new Set<() => void>();

export const runningStep = () => running;

export function noteRunning(step: string) {
  running = step;
  runners.forEach((listener) => listener());
}

export const useRunningStep = () => useSyncExternalStore((listener) => {
  runners.add(listener);
  return () => { runners.delete(listener); };
}, runningStep);
