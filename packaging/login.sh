case $- in
    *i*)
        if [ -t 1 ]; then
            neofetch
            printf '%s\n' 'Stuck and not sure what to do? Type /help for setup information.'
        fi
        ;;
esac
