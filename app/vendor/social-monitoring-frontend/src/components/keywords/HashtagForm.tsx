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

export interface HashtagFormValues {

    hashtag: string;

}

export interface HashtagFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: HashtagFormValues;

    onValidSubmit: (values: HashtagFormValues) => void;

    label?: string;

}

const schema = z.object({

    hashtag: z.string()
        .trim()
        .min(1, "Hashtag is required.")
        .max(100, "Hashtag must be 100 characters or fewer."),

});

const HashtagForm = forwardRef<HashtagFormHandle, Props>(function HashtagForm({

    defaultValues,
    onValidSubmit,
    label = "Hashtag",

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<HashtagFormValues>({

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
                label={label}
                fullWidth
                autoFocus
                {...register("hashtag")}
                error={!!errors.hashtag}
                helperText={errors.hashtag?.message}
            />

        </Stack>

    );

});

export default HashtagForm;
