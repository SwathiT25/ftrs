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

export interface ProfileFormValues {

    profile: string;

}

export interface ProfileFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: ProfileFormValues;

    onValidSubmit: (values: ProfileFormValues) => void;

}

const schema = z.object({

    profile: z.string()
        .trim()
        .min(1, "Profile is required.")
        .max(100, "Profile must be 100 characters or fewer."),

});

const ProfileForm = forwardRef<ProfileFormHandle, Props>(function ProfileForm({

    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<ProfileFormValues>({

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
                label="Profile"
                fullWidth
                autoFocus
                {...register("profile")}
                error={!!errors.profile}
                helperText={errors.profile?.message}
            />

        </Stack>

    );

});

export default ProfileForm;
