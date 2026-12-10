import {
    forwardRef,
    useImperativeHandle,
    useState,
    useEffect,
} from "react";

import {
    Stack,
    TextField,
} from "@mui/material";

export interface TruthSocialKeywordFormValues {

    keyword: string;

    variants: string;

}

export interface TruthSocialKeywordFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: TruthSocialKeywordFormValues;

    onValidSubmit: (values: TruthSocialKeywordFormValues) => void;

}

const TruthSocialKeywordForm = forwardRef<TruthSocialKeywordFormHandle, Props>(
    function TruthSocialKeywordForm({ defaultValues, onValidSubmit }, ref) {

        const [keyword, setKeyword] = useState(defaultValues.keyword);
        const [variants, setVariants] = useState(defaultValues.variants);
        const [error, setError] = useState<string | null>(null);

        useEffect(() => {
            setKeyword(defaultValues.keyword);
            setVariants(defaultValues.variants);
        }, [defaultValues]);

        useImperativeHandle(ref, () => ({
            submit() {
                if (!keyword.trim()) {
                    setError("Topic is required.");
                    return;
                }

                setError(null);

                onValidSubmit({
                    keyword: keyword.trim(),
                    variants,
                });
            },
        }));

        return (

            <Stack spacing={2.5} sx={{ mt: 1 }}>

                <TextField

                    label="Topic Name"

                    value={keyword}

                    onChange={(e) => setKeyword(e.target.value)}

                    error={!!error}

                    helperText={error ?? " "}

                    fullWidth

                    autoFocus

                />

                <TextField

                    label="Search Variants"

                    value={variants}

                    onChange={(e) => setVariants(e.target.value)}

                    helperText="Comma-separated phrases to search for (e.g. india navy, indian navy). Leave blank to use the topic name alone."

                    fullWidth

                    multiline

                    minRows={2}

                />

            </Stack>

        );

    }
);

export default TruthSocialKeywordForm;
