import { useQuery } from "@tanstack/react-query";
import {
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Grid,
    Stack,
    Typography,
} from "@mui/material";

import {
    getBaiduImageOverview,
} from "../../services/baiduImage";

import type { BaiduImagePipelineSummary } from "../../types/baiduImage";

import BaiduImageStatusCard from "../../components/baiduImage/BaiduImageStatusCard";

type ApiError = {
    message?: string;
    response?: {
        status?: number;
        data?: {
            detail?: string | { message?: string };
            message?: string;
        };
    };
};

function getErrorMessage(error: unknown): string {
    const err = error as ApiError | null;

    const detail = err?.response?.data?.detail;

    if (typeof detail === "string" && detail.trim()) {
        return detail;
    }

    if (
        detail &&
        typeof detail === "object" &&
        typeof detail.message === "string"
    ) {
        return detail.message;
    }

    const message = err?.response?.data?.message;

    if (typeof message === "string" && message.trim()) {
        return message;
    }

    if (err?.response?.status === 401) {
        return "Authentication required. Please sign in again.";
    }

    if (err?.response?.status === 403) {
        return "You do not have permission to access this overview.";
    }

    if (err?.response?.status === 404) {
        return "The Baidu Image overview API endpoint was not found.";
    }

    if (err?.response?.status && err.response.status >= 500) {
        return "The backend failed while querying Baidu Image data. Check the FastAPI terminal for the database error.";
    }

    return err?.message || "Unable to connect to the Baidu Image API.";
}

function safeNumber(value: unknown): number {
    const parsed = Number(value ?? 0);
    return Number.isFinite(parsed) ? parsed : 0;
}

function formatNumber(value: unknown): string {
    return safeNumber(value).toLocaleString();
}

export default function BaiduImageOverviewPage() {
    const {
        data,
        isLoading,
        error,
        refetch,
        isFetching,
    } = useQuery({
        queryKey: ["baidu-image-overview"],
        queryFn: getBaiduImageOverview,
        retry: 1,
        refetchOnWindowFocus: true,
    });

    if (isLoading) {
        return (
            <Stack spacing={2}>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Baidu Image
                </Typography>

                <Typography color="text.secondary">
                    Loading overview from the database...
                </Typography>
            </Stack>
        );
    }

    if (error || !data) {
        return (
            <Stack spacing={2}>
                <Typography variant="h4" sx={{ fontWeight: 700 }}>
                    Baidu Image
                </Typography>

                <Alert
                    severity="error"
                    action={
                        <Button
                            color="inherit"
                            size="small"
                            onClick={() => void refetch()}
                            disabled={isFetching}
                        >
                            {isFetching ? "Retrying..." : "Retry"}
                        </Button>
                    }
                >
                    <Typography sx={{ fontWeight: 700 }}>
                        Failed to load Baidu Image overview.
                    </Typography>

                    <Typography
                        variant="body2"
                        sx={{ mt: 0.5, overflowWrap: "anywhere" }}
                    >
                        {getErrorMessage(error)}
                    </Typography>
                </Alert>
            </Stack>
        );
    }

    const executive = data.executive ?? {
        total_images: 0,
        unique_images: 0,
        total_keywords: 0,
        total_sources: 0,
    };

    const rawPipelines: BaiduImagePipelineSummary[] = Array.isArray(data.pipelines)
        ? data.pipelines
        : data.latest_pipeline
          ? [data.latest_pipeline]
          : [];

    const pipelines: BaiduImagePipelineSummary[] = rawPipelines.map(
        (pipeline) => ({
            ...pipeline,
            pipeline_name: "Baidu Image Keyword Monitor",
        }),
    );

    return (
        <Stack spacing={3}>
            <Box
                sx={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: { xs: "flex-start", sm: "center" },
                    gap: 2,
                    flexWrap: "wrap",
                }}
            >
                <Box>
                    <Typography variant="h4" sx={{ fontWeight: 700 }}>
                        Baidu Image
                    </Typography>

                    <Typography color="text.secondary">
                        Live monitoring overview
                    </Typography>
                </Box>

                <Button
                    variant="outlined"
                    onClick={() => void refetch()}
                    disabled={isFetching}
                >
                    {isFetching ? "Refreshing..." : "Refresh"}
                </Button>
            </Box>

            {error && (
                <Alert severity="warning">
                    Refresh failed. The figures below may be from the last
                    successful request.
                    {" "}
                    {getErrorMessage(error)}
                </Alert>
            )}

            <Grid container spacing={2}>
                <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                    <Card sx={{ height: "100%" }}>
                        <CardContent>
                            <Typography color="text.secondary">
                                Total Images
                            </Typography>

                            <Typography variant="h4" sx={{ fontWeight: 700 }}>
                                {formatNumber(executive.total_images)}
                            </Typography>
                        </CardContent>
                    </Card>
                </Grid>

                <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                    <Card sx={{ height: "100%" }}>
                        <CardContent>
                            <Typography color="text.secondary">
                                Unique Images
                            </Typography>

                            <Typography variant="h4" sx={{ fontWeight: 700 }}>
                                {formatNumber(executive.unique_images)}
                            </Typography>
                        </CardContent>
                    </Card>
                </Grid>

                <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                    <Card sx={{ height: "100%" }}>
                        <CardContent>
                            <Typography color="text.secondary">
                                Keywords
                            </Typography>

                            <Typography variant="h4" sx={{ fontWeight: 700 }}>
                                {formatNumber(executive.total_keywords)}
                            </Typography>
                        </CardContent>
                    </Card>
                </Grid>

                <Grid size={{ xs: 12, sm: 6, md: 3 }}>
                    <Card sx={{ height: "100%" }}>
                        <CardContent>
                            <Typography color="text.secondary">
                                Sources
                            </Typography>

                            <Typography variant="h4" sx={{ fontWeight: 700 }}>
                                {formatNumber(executive.total_sources)}
                            </Typography>
                        </CardContent>
                    </Card>
                </Grid>
            </Grid>

            <Box>
                <Typography variant="h6" sx={{ fontWeight: 700, mb: 2 }}>
                    Pipeline Health
                </Typography>

                {pipelines.length === 0 ? (
                    <Alert severity="info">
                        No pipeline runs are available in the database yet.
                    </Alert>
                ) : (
                    <Grid container spacing={3}>
                        {pipelines.map((pipeline, index) => (
                            <Grid
                                key={index}
                                size={{ xs: 12, md: 6 }}
                            >
                                <BaiduImageStatusCard pipeline={pipeline} />
                            </Grid>
                        ))}
                    </Grid>
                )}
            </Box>
        </Stack>
    );
}