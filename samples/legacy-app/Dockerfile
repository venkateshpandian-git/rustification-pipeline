FROM eclipse-temurin:21-jdk-alpine AS build
WORKDIR /src
COPY QuoteService.java .
RUN javac QuoteService.java

FROM eclipse-temurin:21-jre-alpine
WORKDIR /app
COPY --from=build /src/QuoteService.class /app/QuoteService.class
ENV JAVA_TOOL_OPTIONS="-Xmx256m"
EXPOSE 8080
CMD ["java", "QuoteService"]
