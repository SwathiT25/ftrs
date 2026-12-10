import { forwardRef, useEffect, useImperativeHandle, useState } from "react";

import { Stack, TextField } from "@mui/material";

export interface BaiduVideoKeywordFormValues {
    keyword: string;
    group: string;
}

export interface BaiduVideoKeywordFormHandle {
    submit: () => void;
}

interface Props {
    defaultValues: BaiduVideoKeywordFormValues;
    onValidSubmit: (values: BaiduVideoKeywordFormValues) => void;
}

const BaiduVideoKeywordForm = forwardRef<BaiduVideoKeywordFormHandle, Props>(
    ({ defaultValues, onValidSubmit }, ref) => {
        const [keyword, setKeyword] = useState(defaultValues.keyword);
        const [group, setGroup] = useState(defaultValues.group);
        const [touched, setTouched] = useState(false);

        useEffect(() => {
            setKeyword(defaultValues.keyword);
            setGroup(defaultValues.group);
            setTouched(false);
        }, [defaultValues]);

        const keywordError = touched && keyword.trim() === "";

        function submit() {
            setTouched(true);
            if (keyword.trim() === "") return;
            onValidSubmit({
                keyword: keyword.trim(),
                group: group.trim() || "general",
            });
        }

        useImperativeHandle(ref, () => ({ submit }));

        return (
            <Stack spacing={2} sx={{ pt: 1, minWidth: { xs: "100%", sm: 360 } }}>
                <TextField
                    autoFocus
                    label="Keyword"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                    error={keywordError}
                    helperText={keywordError ? "Keyword is required" : " "}
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
                <TextField
                    label="Category"
                    value={group}
                    onChange={(e) => setGroup(e.target.value)}
                    helperText="Used to group keywords (e.g. defence, pakistan)"
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
            </Stack>
        );
    },
);

export default BaiduVideoKeywordForm;
