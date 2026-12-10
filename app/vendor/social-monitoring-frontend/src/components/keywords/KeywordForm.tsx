import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    Stack,
    TextField,
} from "@mui/material";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

export interface KeywordFormValues {

    keyword: string;

}

export interface KeywordFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: KeywordFormValues;

    onValidSubmit: (values: KeywordFormValues) => void;

}

const schema = z.object({

    keyword: z.string()
        .trim()
        .min(1, "Keyword is required.")
        .max(100, "Keyword must be 100 characters or fewer."),

});

const KeywordForm = forwardRef<KeywordFormHandle, Props>(function KeywordForm({

    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<KeywordFormValues>({

        resolver: zodResolver(schema),

        defaultValues,

    });

    useEffect(() => {

        reset(defaultValues);

    }, [defaultValues, reset]);

    useImperativeHandle(ref, () => ({

        submit: () => {

            void handleSubmit(onValidSubmit)();

        },

    }));

    return (

        <Stack spacing={2}>

            <TextField
                label="Keyword"
                fullWidth
                autoFocus
                {...register("keyword")}
                error={!!errors.keyword}
                helperText={errors.keyword?.message}
            />

        </Stack>

    );

});

export default KeywordForm;
