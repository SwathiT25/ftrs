import { formatDate, formatDateTime as formatIst } from "../../utils/dateTime";
import type { GridColDef } from "@mui/x-data-grid";

// Collection stats shown on every keyword / hashtag / profile / channel page,
// matching the columns Twitter's profile table already has. The backend adds
// total_posts, latest_post, last_scraped_at and posts_last_run to each row
// (services/target_stats_service.py).
//
// "keyword" tables say "Latest Post Of The Keyword"; accounts, channels and
// sources say "Latest Post Of The Account".

type TargetKind = "keyword" | "account";

const formatDateTime = (value: unknown, empty: string) =>
    formatIst(value as string, "ist", empty);

// LinkedIn and Snapchat only store the post DATE, which the API returns as
// midnight UTC. Converting that to IST would invent a time (05:30:00), so a
// date-only value is shown as a plain date.
const DATE_ONLY = /^(\d{4}-\d{2}-\d{2})(?:T00:00:00(?:\.0+)?(?:Z|[+-]00:00)?)?$/;

const formatLatestPost = (value: unknown, empty: string) => {
    const dateOnly = value ? DATE_ONLY.exec(String(value)) : null;

    return dateOnly ? formatDate(dateOnly[1]) : formatDateTime(value, empty);
};

export function targetStatsColumns(kind: TargetKind): GridColDef[] {

    return [

        {

            field: "total_posts",

            headerName: "Total Posts",

            width: 130,

            align: "right",

            headerAlign: "right",

        },

        {

            field: "latest_post",

            headerName:
                kind === "keyword"
                    ? "Latest Post Of The Keyword"
                    : "Latest Post Of The Account",

            width: 190,

            valueFormatter: (value) =>

                formatLatestPost(value, "No New Posts"),

        },

        {

            field: "last_scraped_at",

            headerName: "Last Scraped At",

            width: 190,

            valueFormatter: (value) =>

                formatDateTime(value, "—"),

        },

        {

            field: "posts_last_run",

            headerName: "Posts Collected (Last Run)",

            width: 190,

            align: "right",

            headerAlign: "right",

        },

    ];

}
