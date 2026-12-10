import { ToggleButton, ToggleButtonGroup } from "@mui/material";
import { useState } from "react";

import RankedBarList from "./RankedBarList";

interface Props {
    title?: string;
    data: {
        keyword_group: string;
        videos: number;
        comments: number;
    }[];
}

export default function TopContributors({ data }: Props) {
    const [metric, setMetric] = useState<"videos" | "comments">("videos");
    const other = metric === "videos" ? "comments" : "videos";

    return (
        <RankedBarList
            items={data.map((d) => ({
                label: d.keyword_group,
                value: d[metric],
                meta: `${d[other].toLocaleString()} ${other}`,
            }))}
            unit={metric}
            header={
                <ToggleButtonGroup
                    exclusive
                    size="small"
                    value={metric}
                    onChange={(_, v) => v && setMetric(v)}
                    sx={{ mb: 1.5 }}
                >
                    <ToggleButton value="videos" sx={{ py: 0.25, px: 1.5, textTransform: "none" }}>
                        Videos
                    </ToggleButton>
                    <ToggleButton value="comments" sx={{ py: 0.25, px: 1.5, textTransform: "none" }}>
                        Comments
                    </ToggleButton>
                </ToggleButtonGroup>
            }
        />
    );
}
