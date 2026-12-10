import { useState } from "react";

import { useQuery } from "@tanstack/react-query";

import { getPipelineFailures } from "../services/notifications";

const DISMISSED_KEY = "notifications.dismissedPipelineFailureIds";
const REFETCH_INTERVAL_MS = 45000;

function loadDismissedIds(): Set<string> {

    try {

        const raw = localStorage.getItem(DISMISSED_KEY);

        return raw ? new Set(JSON.parse(raw) as string[]) : new Set();

    }
    catch {

        return new Set();

    }

}

function saveDismissedIds(ids: Set<string>): void {

    localStorage.setItem(DISMISSED_KEY, JSON.stringify(Array.from(ids)));

}

export function usePipelineFailureNotifications() {

    const [dismissedIds, setDismissedIds] = useState<Set<string>>(loadDismissedIds);

    const {

        data: failures = [],

        isLoading,

    } = useQuery({

        queryKey: ["pipeline-failure-notifications"],

        queryFn: getPipelineFailures,

        refetchInterval: REFETCH_INTERVAL_MS,

    });

    const visibleFailures = failures.filter((item) => !dismissedIds.has(item.id));

    function dismiss(id: string) {

        setDismissedIds((prev) => {

            const next = new Set(prev);

            next.add(id);

            saveDismissedIds(next);

            return next;

        });

    }

    function dismissAll() {

        setDismissedIds((prev) => {

            const next = new Set(prev);

            failures.forEach((item) => next.add(item.id));

            saveDismissedIds(next);

            return next;

        });

    }

    return {

        failures: visibleFailures,

        count: visibleFailures.length,

        isLoading,

        dismiss,

        dismissAll,

    };

}
